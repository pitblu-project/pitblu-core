"""Current telemetry state, canonical events and stale-data transitions."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from time import monotonic

from pitblu_core.events import EventBus, EventType, TelemetryEvent
from pitblu_core.models import DeviceSnapshot, ProbeReading, TelemetrySource, utc_now


@dataclass(frozen=True, slots=True)
class _BatteryMeasurement:
    observed_at: datetime
    tick: float | None
    percentage: int
    deadline: float


@dataclass(slots=True)
class _CurrentSnapshot:
    snapshot: DeviceSnapshot
    battery_deadline: float
    measurement: _BatteryMeasurement | None
    probe_deadlines: dict[int, float]
    measurement_invalid: bool
    battery_stale: bool = False
    stale_probes: set[int] = field(default_factory=set)

    @property
    def battery_time(self) -> datetime:
        if self.measurement is not None:
            return self.measurement.observed_at
        return self.snapshot.battery_observed_at or self.snapshot.observed_at

    @property
    def battery_percentage(self) -> int | None:
        return (
            None if self.battery_stale or self.measurement is None else self.measurement.percentage
        )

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
    successful_monotonic: float | None = None


class TelemetryState:
    def __init__(
        self,
        events: EventBus,
        *,
        stale_after: float = 15,
        battery_stale_after: float = 350,
        heartbeat_stale_after: float = 15,
        clock: Callable[[], datetime] = utc_now,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        monotonic_clock: Callable[[], float] = monotonic,
    ) -> None:
        if min(stale_after, heartbeat_stale_after, battery_stale_after) <= 0:
            raise ValueError("stale thresholds must be positive")
        self.events = events
        self.battery_stale_after = timedelta(seconds=battery_stale_after)
        self.stale_after = timedelta(seconds=stale_after)
        self.heartbeat_stale_after = timedelta(seconds=heartbeat_stale_after)
        self._clock = clock
        self._sleep = sleep
        self._monotonic = monotonic_clock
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

    def _observation_tick(self, at: datetime, tick: float | None) -> float:
        now = self._monotonic()
        if tick is not None:
            return min(now, tick)
        # Compatibility for adapters that only supply UTC timestamps. Estimate age
        # once at ingestion; never use wall time for subsequent expiry.
        return now - max(0.0, (self._clock() - at).total_seconds())

    async def record(self, device_id: str, snapshot: DeviceSnapshot) -> bool:
        """Store a new cycle and report whether it contains usable probe observations."""
        previous = self._current.get(device_id)
        if previous is not None and snapshot.sequence <= previous.snapshot.sequence:
            await self.mark_stale()
            return False
        if snapshot.successful_communication_at is not None:
            await self.communication_succeeded(
                device_id,
                snapshot.successful_communication_at,
                snapshot.source,
                monotonic_at=snapshot.successful_communication_monotonic,
            )
        now = self._monotonic()
        threshold = self.stale_after.total_seconds()
        cycle_deadline = (
            self._observation_tick(snapshot.observed_at, snapshot.observed_monotonic) + threshold
        )
        # A snapshot gap only hides a valid measurement. A failed read or
        # disconnect invalidates it until a new battery observation arrives.
        measurement = previous.measurement if previous else None
        measurement_invalid = True
        battery_deadline = cycle_deadline
        if snapshot.battery_available and snapshot.battery_percent is not None:
            at = snapshot.battery_observed_at or snapshot.observed_at
            tick = snapshot.battery_observed_monotonic
            if measurement is None or (at, tick) != (measurement.observed_at, measurement.tick):
                measurement = _BatteryMeasurement(
                    at,
                    tick,
                    snapshot.battery_percent,
                    self._observation_tick(at, tick) + self.battery_stale_after.total_seconds(),
                )
                measurement_invalid = False
            elif previous is not None:
                measurement_invalid = previous.measurement_invalid
            battery_deadline = min(cycle_deadline, measurement.deadline)
        probe_deadlines = {
            probe.number: self._observation_tick(probe.observed_at, probe.observed_monotonic)
            + threshold
            for probe in snapshot.probes
        }
        current = _CurrentSnapshot(
            snapshot,
            battery_deadline,
            measurement,
            probe_deadlines,
            measurement_invalid=measurement_invalid,
            battery_stale=measurement_invalid or battery_deadline <= now,
            stale_probes={
                probe.number
                for probe in snapshot.probes
                if probe.available and probe_deadlines[probe.number] <= now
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
        if (
            previous is None
            or previous.battery_stale != current.battery_stale
            or measurement is not previous.measurement
            or current.battery_time != previous.battery_time
        ):
            await self.events.publish(
                TelemetryEvent(
                    type=EventType.BATTERY,
                    sequence=self._sequence(device_id, EventType.BATTERY, None, snapshot.sequence),
                    data={
                        "available": snapshot.battery_available and not current.battery_stale,
                        "percentage": current.battery_percentage,
                    },
                    **(common | {"observed_at": current.battery_time}),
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
        tick = self._monotonic()
        changed: list[str] = []
        for device_id, current in self._current.items():
            snapshot = current.snapshot
            forced = device_id == force_device
            if force_device is not None and not forced:
                continue
            expired = [
                probe
                for probe in snapshot.probes
                if current.probe_available(probe)
                and (
                    forced
                    or current.probe_deadlines[probe.number] <= tick
                    or (now is not None and probe.observed_at <= cutoff)
                )
            ]
            if forced or (
                now is not None and current.battery_time <= now - self.battery_stale_after
            ):
                current.measurement_invalid = True
            expire_battery = not current.battery_stale and (
                current.measurement_invalid
                or current.battery_deadline <= tick
                or (now is not None and snapshot.observed_at <= cutoff)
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
                        **(common | {"observed_at": current.battery_time}),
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
        data["presence"] = probe.presence if available else "unknown"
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
                current.probe_deadlines[probe.number]
                for probe in snapshot.probes
                if current.probe_available(probe)
            ]
            if not current.battery_stale:
                pending.append(current.battery_deadline)
            if not pending:
                return
            delay = max(0.0, min(pending) - self._monotonic())
            await self._sleep(delay)
            if self._current.get(device_id) is current:
                await self.mark_stale()

    async def connection(self, device_id: str, state: str) -> None:
        current = self._current.get(device_id)
        heartbeat = self._heartbeats.get(device_id)
        if current is None and heartbeat is None:
            return
        if current is not None:
            source = current.snapshot.source
        else:
            assert heartbeat is not None
            source = heartbeat.adapter_source
        sequence = current.snapshot.sequence if current else 1
        await self.events.publish(
            TelemetryEvent(
                type=EventType.DEVICE_CONNECTION,
                sequence=self._sequence(device_id, EventType.DEVICE_CONNECTION, None, sequence),
                source=source,
                device_id=device_id,
                data={"state": state},
            )
        )
        if state == "disconnected" and current is not None:
            snapshot = current.snapshot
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
        *,
        monotonic_at: float | None = None,
    ) -> None:
        if observed_at.tzinfo is None:
            raise ValueError("successful communication time must be timezone-aware")
        self.ensure_heartbeat(device_id, source)
        heartbeat = self._heartbeats[device_id]
        previous = heartbeat.last_successful_communication_at
        tick = self._observation_tick(observed_at, monotonic_at)
        if monotonic_at is None and previous is not None and observed_at <= previous:
            return
        if heartbeat.successful_monotonic is not None and tick <= heartbeat.successful_monotonic:
            return
        heartbeat.successful_monotonic = tick
        fresh = self._monotonic() - tick < self.heartbeat_stale_after.total_seconds()
        heartbeat.status = "healthy" if fresh else "stale"
        heartbeat.last_successful_communication_at = observed_at
        heartbeat.successful_source = source
        task = self._heartbeat_stale_tasks.pop(device_id, None)
        if task is not None:
            task.cancel()
        await self._publish_heartbeat(device_id, heartbeat, observed_at=observed_at)
        if fresh:
            self._heartbeat_stale_tasks[device_id] = asyncio.create_task(
                self._mark_heartbeat_stale_after_deadline(device_id, tick)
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
        self, device_id: str, successful_tick: float
    ) -> None:
        delay = max(
            0.0,
            successful_tick + self.heartbeat_stale_after.total_seconds() - self._monotonic(),
        )
        await self._sleep(delay)
        heartbeat = self._heartbeats.get(device_id)
        if (
            heartbeat is not None
            and heartbeat.status == "healthy"
            and heartbeat.successful_monotonic == successful_tick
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

    def inactive_heartbeat(self) -> dict[str, object]:
        """REST placeholder only. Never create an event stream for an inactive registration."""
        return {
            "status": "disconnected",
            "lastSuccessfulCommunicationAt": None,
            "fresh": False,
            "staleAfterSeconds": self.heartbeat_stale_after.total_seconds(),
            "sequence": 1,
            "source": None,
            "sessionId": self.events.session_id,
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
                    "presence": probe.presence if available else "unknown",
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
            "percentage": current.battery_percentage,
            "observedAt": current.battery_time.isoformat(),
            "sequence": snapshot.sequence,
            "source": snapshot.source.value,
        }
