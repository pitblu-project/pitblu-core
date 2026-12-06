"""Current telemetry state, canonical events and stale-data transitions."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from pitblu_core.events import EventBus, EventType, TelemetryEvent
from pitblu_core.models import DeviceSnapshot, ProbeReading, TelemetrySource, utc_now


@dataclass(slots=True)
class _CurrentSnapshot:
    snapshot: DeviceSnapshot
    battery_stale: bool = False
    stale_probes: set[int] = field(default_factory=set)

    def probe_available(self, probe: ProbeReading) -> bool:
        return probe.available and probe.number not in self.stale_probes

    @property
    def available(self) -> bool:
        return any(self.probe_available(probe) for probe in self.snapshot.probes)


@dataclass(slots=True)
class _HeartbeatState:
    adapter_source: TelemetrySource
    status: str = "unknown"
    last_successful_communication_at: datetime | None = None
    successful_source: TelemetrySource | None = None
    sequence: int = 0


class TelemetryState:
    def __init__(
        self,
        events: EventBus,
        *,
        stale_after: float = 15,
        heartbeat_stale_after: float = 15,
        clock: Callable[[], datetime] = utc_now,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if min(stale_after, heartbeat_stale_after) <= 0:
            raise ValueError("stale thresholds must be positive")
        self.events = events
        self.stale_after = timedelta(seconds=stale_after)
        self.heartbeat_stale_after = timedelta(seconds=heartbeat_stale_after)
        self._clock = clock
        self._sleep = sleep
        self._current: dict[str, _CurrentSnapshot] = {}
        self._stale_tasks: dict[str, asyncio.Task[None]] = {}
        self._heartbeats: dict[str, _HeartbeatState] = {}
        self._heartbeat_stale_tasks: dict[str, asyncio.Task[None]] = {}
        # Public IDs can be reused after deletion. Keep stream sequences for the session.
        self._event_sequences: dict[tuple[str, EventType, int | None], int] = {}

    def _sequence(
        self,
        device_id: str,
        event_type: EventType,
        probe: int | None,
        observed_sequence: int,
    ) -> int:
        key = (device_id, event_type, probe)
        sequence = max(observed_sequence, self._event_sequences.get(key, 0) + 1)
        self._event_sequences[key] = sequence
        return sequence

    async def record(self, device_id: str, snapshot: DeviceSnapshot) -> bool:
        """Store a new cycle and report whether it contains usable probe observations."""
        previous = self._current.get(device_id)
        if previous is not None and snapshot.observed_at <= previous.snapshot.observed_at:
            await self.mark_stale()
            return False
        if snapshot.successful_communication_at is not None:
            await self.communication_succeeded(
                device_id,
                snapshot.successful_communication_at,
                snapshot.source,
            )
        cutoff = self._clock() - self.stale_after
        current = _CurrentSnapshot(
            snapshot,
            battery_stale=snapshot.observed_at <= cutoff,
            stale_probes={
                probe.number
                for probe in snapshot.probes
                if probe.available and probe.observed_at <= cutoff
            },
        )
        self._current[device_id] = current
        previous_task = self._stale_tasks.pop(device_id, None)
        if previous_task is not None:
            previous_task.cancel()
        self._stale_tasks[device_id] = asyncio.create_task(
            self._mark_stale_after_deadline(device_id, current)
        )
        common = {
            "source": snapshot.source,
            "device_id": device_id,
            "observed_at": snapshot.observed_at,
        }
        await self.events.publish(
            TelemetryEvent(
                type=EventType.DEVICE_AVAILABILITY,
                sequence=self._sequence(
                    device_id, EventType.DEVICE_AVAILABILITY, None, snapshot.sequence
                ),
                data={"available": current.available},
                **common,
            )
        )
        await self.events.publish(
            TelemetryEvent(
                type=EventType.DEVICE_CONNECTION,
                sequence=self._sequence(
                    device_id, EventType.DEVICE_CONNECTION, None, snapshot.sequence
                ),
                data={"state": "polling"},
                **common,
            )
        )
        battery_time = snapshot.battery_observed_at or snapshot.observed_at
        previous_battery_time = (
            previous.snapshot.battery_observed_at or previous.snapshot.observed_at
            if previous
            else None
        )
        if (
            previous is None
            or previous.battery_stale != current.battery_stale
            or battery_time != previous_battery_time
        ):
            await self.events.publish(
                TelemetryEvent(
                    type=EventType.BATTERY,
                    sequence=self._sequence(device_id, EventType.BATTERY, None, snapshot.sequence),
                    data={
                        "available": snapshot.battery_available and not current.battery_stale,
                        "percentage": None if current.battery_stale else snapshot.battery_percent,
                    },
                    **(common | {"observed_at": battery_time}),
                )
            )
        for probe in snapshot.probes:
            available = current.probe_available(probe)
            reason = "stale" if probe.number in current.stale_probes else None
            await self._publish_probe_availability(
                device_id, probe, available=available, reason=reason
            )
            if available and probe.temperature_c is not None:
                await self.events.publish(
                    TelemetryEvent(
                        type=EventType.PROBE_TEMPERATURE,
                        sequence=self._sequence(
                            device_id, EventType.PROBE_TEMPERATURE, probe.number, probe.sequence
                        ),
                        probe=probe.number,
                        data={"temperatureC": probe.temperature_c},
                        **(common | {"observed_at": probe.observed_at}),
                    )
                )
        return current.available

    async def mark_stale(
        self, now: datetime | None = None, *, force_device: str | None = None, reason: str = "stale"
    ) -> tuple[str, ...]:
        current_time = now or self._clock()
        cutoff = current_time - self.stale_after
        changed: list[str] = []
        for device_id, current in self._current.items():
            snapshot = current.snapshot
            forced = device_id == force_device
            if force_device is not None and not forced:
                continue
            expired = [
                probe
                for probe in snapshot.probes
                if current.probe_available(probe) and (forced or probe.observed_at <= cutoff)
            ]
            expire_battery = not current.battery_stale and (
                forced or snapshot.observed_at <= cutoff
            )
            if not expired and not expire_battery:
                continue
            was_available = current.available
            current.stale_probes.update(probe.number for probe in expired)
            if expire_battery:
                current.battery_stale = True
            changed.append(device_id)
            common = {
                "source": snapshot.source,
                "device_id": device_id,
                "observed_at": current_time,
            }
            if was_available and not current.available:
                await self.events.publish(
                    TelemetryEvent(
                        type=EventType.DEVICE_AVAILABILITY,
                        sequence=self._sequence(
                            device_id, EventType.DEVICE_AVAILABILITY, None, snapshot.sequence
                        ),
                        data={"available": False, "reason": reason},
                        **common,
                    )
                )
            if expire_battery:
                await self.events.publish(
                    TelemetryEvent(
                        type=EventType.BATTERY,
                        sequence=self._sequence(
                            device_id, EventType.BATTERY, None, snapshot.sequence
                        ),
                        data={"available": False, "percentage": None, "reason": reason},
                        **(
                            common
                            | {"observed_at": snapshot.battery_observed_at or snapshot.observed_at}
                        ),
                    )
                )
            for probe in expired:
                await self._publish_probe_availability(
                    device_id, probe, available=False, reason=reason
                )
        return tuple(changed)

    async def _publish_probe_availability(
        self, device_id: str, probe: ProbeReading, *, available: bool, reason: str | None
    ) -> None:
        data: dict[str, object] = {"available": available, "present": probe.present}
        if reason is not None:
            data["reason"] = reason
        if probe.error_code is not None:
            data["errorCode"] = probe.error_code
        await self.events.publish(
            TelemetryEvent(
                type=EventType.PROBE_AVAILABILITY,
                sequence=self._sequence(
                    device_id, EventType.PROBE_AVAILABILITY, probe.number, probe.sequence
                ),
                source=probe.source,
                device_id=device_id,
                observed_at=probe.observed_at,
                probe=probe.number,
                data=data,
            )
        )

    async def _mark_stale_after_deadline(self, device_id: str, current: _CurrentSnapshot) -> None:
        snapshot = current.snapshot
        while self._current.get(device_id) is current:
            pending = [
                probe.observed_at for probe in snapshot.probes if current.probe_available(probe)
            ]
            if not current.battery_stale:
                pending.append(snapshot.observed_at)
            if not pending:
                return
            delay = max(0.0, (min(pending) + self.stale_after - self._clock()).total_seconds())
            await self._sleep(delay)
            if self._current.get(device_id) is current:
                await self.mark_stale()

    async def connection(self, device_id: str, state: str) -> None:
        current = self._current.get(device_id)
        if current is None:
            return
        snapshot = current.snapshot
        await self.events.publish(
            TelemetryEvent(
                type=EventType.DEVICE_CONNECTION,
                sequence=self._sequence(
                    device_id, EventType.DEVICE_CONNECTION, None, snapshot.sequence
                ),
                source=snapshot.source,
                device_id=device_id,
                data={"state": state},
            )
        )
        if state == "disconnected":
            await self.mark_stale(force_device=device_id, reason="disconnected")
            await self.events.publish(
                TelemetryEvent(
                    type=EventType.DEVICE_AVAILABILITY,
                    sequence=self._sequence(
                        device_id, EventType.DEVICE_AVAILABILITY, None, snapshot.sequence
                    ),
                    source=snapshot.source,
                    device_id=device_id,
                    data={"available": False, "reason": "disconnected"},
                )
            )

    def ensure_heartbeat(self, device_id: str, source: TelemetrySource) -> None:
        self._heartbeats.setdefault(device_id, _HeartbeatState(adapter_source=source))

    async def register_heartbeat(self, device_id: str, source: TelemetrySource) -> None:
        self.ensure_heartbeat(device_id, source)
        heartbeat = self._heartbeats[device_id]
        if heartbeat.sequence == 0:
            await self._publish_heartbeat(device_id, heartbeat, observed_at=utc_now())

    async def communication_succeeded(
        self,
        device_id: str,
        observed_at: datetime,
        source: TelemetrySource,
    ) -> None:
        if observed_at.tzinfo is None:
            raise ValueError("successful communication time must be timezone-aware")
        self.ensure_heartbeat(device_id, source)
        heartbeat = self._heartbeats[device_id]
        previous = heartbeat.last_successful_communication_at
        if previous is not None and observed_at <= previous:
            return
        fresh = self._clock() - observed_at < self.heartbeat_stale_after
        heartbeat.status = "healthy" if fresh else "stale"
        heartbeat.last_successful_communication_at = observed_at
        heartbeat.successful_source = source
        task = self._heartbeat_stale_tasks.pop(device_id, None)
        if task is not None:
            task.cancel()
        await self._publish_heartbeat(device_id, heartbeat, observed_at=observed_at)
        if fresh:
            self._heartbeat_stale_tasks[device_id] = asyncio.create_task(
                self._mark_heartbeat_stale_after_deadline(device_id, observed_at)
            )

    async def heartbeat_disconnected(self, device_id: str) -> None:
        heartbeat = self._heartbeats.get(device_id)
        if heartbeat is None:
            return
        task = self._heartbeat_stale_tasks.pop(device_id, None)
        if task is not None:
            task.cancel()
        if heartbeat.status != "disconnected":
            heartbeat.status = "disconnected"
            await self._publish_heartbeat(device_id, heartbeat, observed_at=utc_now())

    async def heartbeat_expected(self, device_id: str) -> None:
        heartbeat = self._heartbeats.get(device_id)
        if heartbeat is None or heartbeat.status != "disconnected":
            return
        heartbeat.status = (
            "unknown" if heartbeat.last_successful_communication_at is None else "stale"
        )
        await self._publish_heartbeat(device_id, heartbeat, observed_at=utc_now())

    async def _mark_heartbeat_stale_after_deadline(
        self, device_id: str, successful_at: datetime
    ) -> None:
        delay = max(
            0.0,
            (successful_at + self.heartbeat_stale_after - self._clock()).total_seconds(),
        )
        await self._sleep(delay)
        heartbeat = self._heartbeats.get(device_id)
        if (
            heartbeat is not None
            and heartbeat.status == "healthy"
            and heartbeat.last_successful_communication_at == successful_at
        ):
            heartbeat.status = "stale"
            await self._publish_heartbeat(device_id, heartbeat, observed_at=self._clock())

    async def _publish_heartbeat(
        self,
        device_id: str,
        heartbeat: _HeartbeatState,
        *,
        observed_at: datetime,
    ) -> None:
        heartbeat.sequence = self._sequence(
            device_id,
            EventType.THERMOMETER_HEARTBEAT,
            None,
            heartbeat.sequence + 1,
        )
        await self.events.publish(
            TelemetryEvent(
                type=EventType.THERMOMETER_HEARTBEAT,
                sequence=heartbeat.sequence,
                source=heartbeat.adapter_source,
                device_id=device_id,
                observed_at=observed_at,
                data=self._heartbeat_data(heartbeat),
            )
        )

    def _heartbeat_data(self, heartbeat: _HeartbeatState) -> dict[str, object]:
        return {
            "status": heartbeat.status,
            "lastSuccessfulCommunicationAt": (
                heartbeat.last_successful_communication_at.isoformat()
                if heartbeat.last_successful_communication_at is not None
                else None
            ),
            "fresh": heartbeat.status == "healthy",
            "staleAfterSeconds": self.heartbeat_stale_after.total_seconds(),
        }

    def heartbeat(self, device_id: str, *, desired_state: str) -> dict[str, object]:
        heartbeat = self._heartbeats.get(device_id)
        if heartbeat is None:
            raise KeyError(device_id)
        data = self._heartbeat_data(heartbeat)
        if desired_state == "disconnected":
            data["status"] = "disconnected"
            data["fresh"] = False
        elif heartbeat.status == "disconnected":
            data["status"] = (
                "unknown" if heartbeat.last_successful_communication_at is None else "stale"
            )
            data["fresh"] = False
        sequence = self._event_sequences.get((device_id, EventType.THERMOMETER_HEARTBEAT, None), 0)
        return data | {
            "sequence": max(1, sequence),
            "source": (
                heartbeat.successful_source.value
                if heartbeat.successful_source is not None
                else None
            ),
            "sessionId": self.events.session_id,
        }

    async def remove(self, device_id: str) -> None:
        await self.connection(device_id, "disconnected")
        await self.heartbeat_disconnected(device_id)
        task = self._stale_tasks.pop(device_id, None)
        if task is not None:
            task.cancel()
        heartbeat_task = self._heartbeat_stale_tasks.pop(device_id, None)
        if heartbeat_task is not None:
            heartbeat_task.cancel()
        # EventBus keeps terminal events for MQTT reconciliation after overflow.
        self._current.pop(device_id, None)
        self._heartbeats.pop(device_id, None)

    async def close(self) -> None:
        tasks = (*self._stale_tasks.values(), *self._heartbeat_stale_tasks.values())
        self._stale_tasks.clear()
        self._heartbeat_stale_tasks.clear()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def probes(self, device_id: str) -> list[dict[str, object]]:
        current = self._current.get(device_id)
        if current is None:
            return []
        result: list[dict[str, object]] = []
        for probe in current.snapshot.probes:
            available = current.probe_available(probe)
            result.append(
                {
                    "probe": probe.number,
                    "available": available,
                    "present": probe.present,
                    "fresh": available,
                    "temperatureC": probe.temperature_c if available else None,
                    "observedAt": probe.observed_at.isoformat(),
                    "sequence": probe.sequence,
                    "source": probe.source.value,
                    "errorCode": "stale"
                    if probe.number in current.stale_probes
                    else probe.error_code,
                }
            )
        return result

    def battery(self, device_id: str) -> dict[str, object] | None:
        current = self._current.get(device_id)
        if current is None:
            return None
        snapshot = current.snapshot
        return {
            "available": snapshot.battery_available and not current.battery_stale,
            "fresh": snapshot.battery_available and not current.battery_stale,
            "percentage": None if current.battery_stale else snapshot.battery_percent,
            "observedAt": (snapshot.battery_observed_at or snapshot.observed_at).isoformat(),
            "sequence": snapshot.sequence,
            "source": snapshot.source.value,
        }
