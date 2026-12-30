"""Administrative service used by the REST transport."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
from collections.abc import Awaitable, Callable, Coroutine
from time import monotonic
from typing import Literal
from uuid import uuid4

from pitblu_core.adapters.base import AdapterError, DeviceAdapter
from pitblu_core.connection import BackoffPolicy, ConnectionState, ConnectionStateMachine
from pitblu_core.events import EventBus, EventType, TelemetryEvent
from pitblu_core.models import DiscoveredDevice, utc_now
from pitblu_core.storage import AdministrativeStore
from pitblu_core.telemetry import TelemetryState


class ResourceNotFoundError(LookupError):
    pass


class StateConflictError(RuntimeError):
    pass


_SAFE_ADAPTER_FAILURES = frozenset(
    {
        "BLE scan timed out",
        "BLE connection and GATT service resolution timed out",
        "application challenge write timed out",
        "device challenge read timed out",
        "device response write timed out",
        "device challenge has an invalid length",
        "BLE connection belongs to another device",
        "BLE connection is not initialised",
        "BLE connection could not be released",
        "BLE disconnect timed out",
        "registered-device BlueZ command failed",
        "registered-device BlueZ connection could not be released",
        "registered-device BlueZ recovery unavailable",
    }
)


def _safe_failure_detail(error: Exception) -> str | None:
    """Expose only fixed first-party adapter messages, never a BLE library message."""

    if type(error) is not AdapterError:
        return None
    detail = str(error)
    return detail if detail in _SAFE_ADAPTER_FAILURES else None


def _device_view(row: dict[str, object]) -> dict[str, object]:
    return {
        "deviceId": row["device_id"],
        "name": row["name"],
        "friendlyName": row["friendly_name"],
        "model": row["model"],
        "automaticReconnection": bool(row["auto_reconnect"]),
        "desiredState": row["desired_state"],
        "observedState": row["observed_state"],
        "createdAt": row["created_at"],
    }


def _operation_view(row: dict[str, object]) -> dict[str, object]:
    return {
        "operationId": row["operation_id"],
        "kind": row["kind"],
        "deviceId": row["device_id"],
        "status": row["status"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
        "errorCode": row["error_code"],
    }


class AdministrationService:
    def __init__(
        self,
        adapter: DeviceAdapter,
        store: AdministrativeStore,
        telemetry: TelemetryState | None = None,
        *,
        poll_interval: float = 5,
        degraded_after: int = 3,
        reconnect_after: float = 30,
        stable_after: float = 60,
        scan_duration: float = 5,
        missing_scan_interval: float = 15,
        connected_scan_interval: float = 60,
        shutdown_timeout: float = 10,
        connection_attempt_timeout: float = 150,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        if poll_interval <= 0:
            raise ValueError("poll interval must be positive")
        if connection_attempt_timeout <= 0:
            raise ValueError("connection attempt timeout must be positive")
        self.adapter = adapter
        self.store = store
        self.telemetry = telemetry or TelemetryState(EventBus())
        self.poll_interval = poll_interval
        self._candidates: dict[str, DiscoveredDevice] = {}
        self._selections: dict[str, tuple[DiscoveredDevice, float]] = {}
        self._selection_ttl = 300.0
        self._selection_limit = 256
        self._scan_results: dict[str, list[dict[str, object]]] = {}
        self._connected_device: str | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        self._polling_tasks: dict[str, asyncio.Task[None]] = {}
        self._recoveries: dict[str, asyncio.Task[None]] = {}
        self._recovery_attempts: set[str] = set()
        self._backoffs: dict[str, BackoffPolicy] = {}
        self._connection_progress: dict[str, tuple[str, str, float]] = {}
        self._active: dict[str, dict[str, object]] = {}
        self._deleting: set[str] = set()
        self._io_lock = asyncio.Lock()
        self._owner: str | None = None
        self._closing = False
        self._sleep = sleep
        self._clock = clock
        self.degraded_after = degraded_after
        self.reconnect_after = reconnect_after
        self.stable_after = stable_after
        self.scan_duration = scan_duration
        self.missing_scan_interval = missing_scan_interval
        self.connected_scan_interval = connected_scan_interval
        self._discovery_task: asyncio.Task[None] | None = None
        self.discovery_error: str | None = None
        self.shutdown_timeout = shutdown_timeout
        self.connection_attempt_timeout = connection_attempt_timeout
        self._started_at = self._clock()
        self._recovery_attempt_count = 0
        self._poll_failure_count = 0
        self.last_error: str | None = None
        self.last_failure_stage: str | None = None
        self.last_failure_type: str | None = None
        self.last_failure_detail: str | None = None

    def matches_adapter(self, row: dict[str, object]) -> bool:
        return self._matches_identity(row.get("identity"))

    def _matches_identity(self, identity: object) -> bool:
        if not isinstance(identity, str) or not identity:
            # A legacy discovery ID or display name cannot establish provenance.
            return False
        return (identity == "simulated-igrill-v202") == (self.adapter.source.value == "simulated")

    async def start(self) -> None:
        self.store.interrupt_operations(utc_now().isoformat())
        self._discovery_task = asyncio.create_task(self._discovery_loop())
        for row in self.store.devices():
            device_id = str(row["device_id"])
            await self._register_heartbeat(device_id)
            self.store.update_device(device_id, {"observed_state": "disconnected"})
            if (
                self.matches_adapter(row)
                and row["desired_state"] == "connected"
                and row["auto_reconnect"]
                and self._owner is None
            ):
                self._owner = device_id
                self._schedule_recovery(device_id, immediate=True)

    async def _register_heartbeat(self, device_id: str) -> None:
        row = self.store.device(device_id)
        if row is None or not self.matches_adapter(row):
            return
        await self.telemetry.register_heartbeat(device_id, self.adapter.source)
        if row["desired_state"] == "disconnected":
            await self.telemetry.heartbeat_disconnected(device_id)

    def _remember_candidates(self, candidates: tuple[DiscoveredDevice, ...]) -> None:
        now = self._clock()
        self._selections = {key: entry for key, entry in self._selections.items() if entry[1] > now}
        self._candidates = {item.discovery_id: item for item in candidates}
        for item in candidates:
            self._selections[item.discovery_id] = (item, now + self._selection_ttl)
        while len(self._selections) > self._selection_limit:
            oldest = min(self._selections, key=lambda key: self._selections[key][1])
            del self._selections[oldest]
            self._candidates.pop(oldest, None)

    def _selection(self, discovery_id: str) -> DiscoveredDevice | None:
        entry = self._selections.get(discovery_id)
        if entry is not None:
            if entry[1] > self._clock():
                candidate = entry[0]
                # A stale native handle is not usable; only a known private identity
                # may survive replacement of the adapter's current scan cache.
                if candidate._identity is not None or discovery_id in self._candidates:
                    return candidate
            return None
        # Direct candidate injection is used by adapter integration tests. Normal
        # scans always register an expiry alongside their candidates.
        return self._candidates.get(discovery_id)

    async def _discovery_loop(self) -> None:
        while not self._closing:
            interval = (
                self.connected_scan_interval
                if self.adapter.is_connected
                else self.missing_scan_interval
            )
            await asyncio.sleep(interval)
            try:
                async with self._io_lock:
                    # Never compete with live polling or a pending connect.
                    if (
                        self.adapter.is_connected
                        or self._recoveries
                        or any(self._active_operation(d) for d in self._active)
                    ):
                        continue
                    candidates = await self.adapter.discover(self.scan_duration)
                self._remember_candidates(candidates)
                self.discovery_error = None
            except Exception:
                self.discovery_error = "bluetooth_scan_failed"

    async def _event(self, operation: dict[str, object]) -> None:
        await self.telemetry.events.publish(
            TelemetryEvent(
                type=EventType.OPERATION,
                sequence=1,
                source=self.adapter.source,
                device_id=str(operation["device_id"]) if operation.get("device_id") else None,
                data={
                    "operationId": operation["operation_id"],
                    "kind": operation["kind"],
                    "status": operation["status"],
                    "errorCode": operation.get("error_code"),
                },
            )
        )

    def _new_operation(self, kind: str, device_id: str | None = None) -> dict[str, object]:
        timestamp = utc_now().isoformat()
        row: dict[str, object] = {
            "operation_id": uuid4().hex,
            "kind": kind,
            "device_id": device_id,
            "status": "queued",
            "created_at": timestamp,
            "updated_at": timestamp,
            "error_code": None,
        }
        self.store.save_operation(row)
        return row

    def _finish(self, row: dict[str, object], error: Exception | None = None) -> dict[str, object]:
        row["status"] = "succeeded" if error is None else "failed"
        row["error_code"] = None if error is None else "device_operation_failed"
        row["updated_at"] = utc_now().isoformat()
        self.store.save_operation(row)
        self._schedule(self._event(row.copy()))
        return _operation_view(row)

    def _schedule(self, coroutine: Coroutine[object, object, None]) -> None:
        task = asyncio.create_task(coroutine)
        self._tasks.add(task)

        def finished(done: asyncio.Task[None]) -> None:
            self._tasks.discard(done)
            if not done.cancelled() and done.exception() is not None:
                self.last_error = "background_task_failed"
                logging.getLogger(__name__).error('{"event":"background_task_failed"}')

        task.add_done_callback(finished)

    def start_scan(self, duration: float) -> dict[str, object]:
        if self._closing:
            raise StateConflictError("service is stopping")
        for row in self.store.operations():
            if row["kind"] == "scan" and row["status"] in {"queued", "running"}:
                return _operation_view(row)
        if self.adapter.is_connected:
            raise StateConflictError("disconnect before starting a Bluetooth scan")
        operation = self._new_operation("scan")
        self._schedule(self._execute_scan(operation, duration))
        return _operation_view(operation)

    async def _execute_scan(self, operation: dict[str, object], duration: float) -> None:
        operation["status"] = "running"
        operation["updated_at"] = utc_now().isoformat()
        self.store.save_operation(operation)
        try:
            async with self._io_lock:
                if self.adapter.is_connected:
                    raise StateConflictError("disconnect before starting a Bluetooth scan")
                candidates = await self.adapter.discover(duration)
            self._remember_candidates(candidates)
            results: list[dict[str, object]] = [
                {
                    "discoveryId": candidate.discovery_id,
                    "name": candidate.name,
                    "model": candidate.model,
                    "rssi": candidate.rssi,
                }
                for candidate in candidates
            ]
            self._scan_results[str(operation["operation_id"])] = results
            while len(self._scan_results) > 100:
                self._scan_results.pop(next(iter(self._scan_results)))
        except asyncio.CancelledError:
            operation.update(
                {
                    "status": "failed",
                    "error_code": "interrupted",
                    "updated_at": utc_now().isoformat(),
                }
            )
            self.store.save_operation(operation)
            raise
        except Exception as exc:
            self._finish(operation, exc)
            return
        self._finish(operation)

    def scan_result(self, operation_id: str) -> dict[str, object]:
        operation = self.operation(operation_id)
        if operation["kind"] != "scan":
            raise ResourceNotFoundError("scan not found")
        return operation | {"devices": self._scan_results.get(operation_id, [])}

    def register(
        self,
        discovery_id: str,
        friendly_name: str | None,
        automatic_reconnection: bool,
    ) -> dict[str, object]:
        candidate = self._selection(discovery_id)
        if candidate is None:
            raise StateConflictError("discovery result is no longer available")
        if candidate._identity is not None and any(
            row.get("identity") == candidate._identity for row in self.store.devices()
        ):
            raise StateConflictError("device is already registered")
        base = re.sub(r"[^a-z0-9]+", "-", candidate.name.lower()).strip("-")
        device_id = base or f"igrill-{uuid4().hex[:8]}"
        if self.store.device(device_id) is not None:
            if not candidate._identity:
                raise StateConflictError("ambiguous device identity")
            device_id = f"igrill-{uuid4().hex}"
        row: dict[str, object] = {
            "device_id": device_id,
            "discovery_id": discovery_id,
            "name": candidate.name,
            "friendly_name": friendly_name,
            "model": candidate.model,
            "auto_reconnect": automatic_reconnection,
            "desired_state": "disconnected",
            "observed_state": "discovered",
            "created_at": utc_now().isoformat(),
            "identity": candidate._identity,
        }
        self.store.save_device(row)
        self._schedule(self._register_heartbeat(device_id))
        return self._device_view(row)

    def devices(self) -> list[dict[str, object]]:
        return [self._device_view(row) for row in self.store.devices()]

    def device(self, device_id: str) -> dict[str, object]:
        row = self.store.device(device_id)
        if row is None:
            raise ResourceNotFoundError("device not found")
        return self._device_view(row)

    def _device_view(self, row: dict[str, object]) -> dict[str, object]:
        device_id = str(row["device_id"])
        if not self.matches_adapter(row):
            return _device_view(row) | {
                "observedState": "disconnected",
                "heartbeat": self.telemetry.inactive_heartbeat(),
            }
        self.telemetry.ensure_heartbeat(device_id, self.adapter.source)
        return _device_view(row) | {
            "heartbeat": self.telemetry.heartbeat(
                device_id,
                desired_state=str(row["desired_state"]),
            )
        }

    def patch_device(
        self,
        device_id: str,
        friendly_name: str | None,
        automatic_reconnection: bool | None,
        discovery_id: str | None = None,
        *,
        update_friendly_name: bool = True,
    ) -> dict[str, object]:
        if device_id in self._deleting:
            raise StateConflictError("device deletion is in progress")
        values: dict[str, object] = {}
        if update_friendly_name:
            values["friendly_name"] = friendly_name
        if discovery_id is not None:
            stored = self.store.device(device_id)
            if stored is None:
                raise ResourceNotFoundError("device not found")
            if stored.get("identity") and not self.matches_adapter(stored):
                raise StateConflictError("Registration belongs to the other adapter")
            if self._owner == device_id:
                raise StateConflictError("disconnect before selecting a device identity")
            candidate = self._selection(discovery_id)
            if candidate is None:
                raise StateConflictError("discovery result is no longer available")
            if not self._matches_identity(candidate._identity):
                raise StateConflictError("Select a known identity on this adapter")
            if any(
                row["device_id"] != device_id and row.get("identity") == candidate._identity
                for row in self.store.devices()
            ):
                raise StateConflictError("device identity is already registered")
            values.update({"identity": candidate._identity, "discovery_id": discovery_id})
        if automatic_reconnection is not None:
            values["auto_reconnect"] = automatic_reconnection
        if values and not self.store.update_device(device_id, values):
            raise ResourceNotFoundError("device not found")
        if automatic_reconnection is False and device_id not in self._recovery_attempts:
            task = self._recoveries.get(device_id)
            if task is not None and not task.cancelling():
                task.cancel()
        elif automatic_reconnection is True:
            row = self.store.device(device_id)
            if (
                row
                and self.matches_adapter(row)
                and row["desired_state"] == "connected"
                and self._owner in {None, device_id}
            ):
                self._owner = device_id
                self._resume_recovery(device_id)
        return self.device(device_id)

    async def delete_device(self, device_id: str) -> None:
        self.device(device_id)
        if device_id in self._deleting or self._active_operation(device_id):
            raise StateConflictError("device operation is in progress")
        self._deleting.add(device_id)
        self.store.update_device(device_id, {"desired_state": "disconnected"})
        try:
            await self._stop_recovery(device_id)
            try:
                await self._release_link(device_id)
            except Exception as exc:
                await self._record_disconnect(device_id)
                raise StateConflictError("BLE connection could not be released") from exc
            await self.telemetry.remove(device_id)
            self.store.delete_device(device_id)
            self._active.pop(device_id, None)
            self._backoffs.pop(device_id, None)
            if self._owner == device_id:
                self._owner = None
        finally:
            self._deleting.remove(device_id)

    def _active_operation(self, device_id: str) -> dict[str, object] | None:
        operation = self._active.get(device_id)
        return operation if operation and operation["status"] in {"queued", "running"} else None

    def start_connection_operation(
        self, device_id: str, action: Literal["connect", "disconnect", "reconnect"]
    ) -> dict[str, object]:
        row = self.store.device(device_id)
        if row is None:
            raise ResourceNotFoundError("device not found")
        if not self.matches_adapter(row):
            raise StateConflictError("Select a registration with a known identity on this adapter")
        if self._closing:
            raise StateConflictError("service is stopping")
        if device_id in self._deleting:
            raise StateConflictError("device deletion is in progress")
        active = self._active_operation(device_id)
        if active:
            if active["kind"] == action:
                return _operation_view(active)
            raise StateConflictError("device operation is in progress")
        if action != "disconnect":
            if self._owner not in {None, device_id}:
                raise StateConflictError("adapter is owned by another registered device")
            self._owner = device_id
        desired = "disconnected" if action == "disconnect" else "connected"
        self.store.update_device(device_id, {"desired_state": desired})
        operation = self._new_operation(action, device_id)
        self._active[device_id] = operation
        self._schedule(self._execute_connection(operation, device_id, action))
        return _operation_view(operation)

    async def _release_link(self, device_id: str) -> None:
        await self._stop_polling(device_id)
        # The reservation exists before connect() and survives a failed release.
        # A snapshot and its polling task are not evidence of who owns the link.
        if self._owner == device_id:
            async with self._io_lock:
                await self.adapter.disconnect()
                if self.adapter.is_connected:
                    raise AdapterError("BLE connection could not be released")
            self._connected_device = None

    async def _record_disconnect(self, device_id: str) -> None:
        live_link = self._owner == device_id and self.adapter.is_connected
        observed = "degraded" if live_link else "disconnected"
        self.store.update_device(device_id, {"observed_state": observed})
        await self.telemetry.connection(device_id, observed)
        if observed == "degraded":
            await self.telemetry.mark_stale(force_device=device_id, reason="disconnect_failed")
        await self.telemetry.heartbeat_disconnected(device_id)

    async def _cleanup_connection_attempt(self, device_id: str) -> None:
        with contextlib.suppress(Exception):
            async with asyncio.timeout(self.shutdown_timeout):
                await self._release_link(device_id)
        observed = "degraded" if self.adapter.is_connected else "disconnected"
        self.store.update_device(device_id, {"observed_state": observed})
        await self.telemetry.connection(device_id, observed)
        row = self.store.device(device_id)
        if row and row["desired_state"] == "disconnected":
            await self.telemetry.heartbeat_disconnected(device_id)

    async def _execute_connection(
        self,
        operation: dict[str, object],
        device_id: str,
        action: Literal["connect", "disconnect", "reconnect"],
        *,
        recovering: bool = False,
    ) -> None:
        operation["status"] = "running"
        operation["updated_at"] = utc_now().isoformat()
        self.store.save_operation(operation)
        row = self.store.device(device_id)
        if row is None:
            self._finish(operation, ResourceNotFoundError("device not found"))
            return
        stage = "prepare"
        connection_started = False
        started = monotonic()
        stage_started = started
        operation_id = str(operation["operation_id"])
        self._connection_progress[operation_id] = (device_id, stage, stage_started)

        def set_stage(next_stage: str) -> None:
            nonlocal stage, stage_started
            now = monotonic()
            logging.getLogger(__name__).info(
                json.dumps(
                    {
                        "event": "device_connection_stage",
                        "deviceId": device_id,
                        "operationId": operation_id,
                        "finishedStage": stage,
                        "stageSeconds": round(now - stage_started, 3),
                        "stage": next_stage,
                    }
                )
            )
            stage, stage_started = next_stage, now
            self._connection_progress[operation_id] = (device_id, stage, stage_started)

        deadline = asyncio.timeout(self.connection_attempt_timeout)
        try:
            async with deadline:
                if not recovering:
                    await self._stop_recovery(device_id)
                if action == "disconnect":
                    set_stage("disconnect")
                    await self._release_link(device_id)
                    if self._owner == device_id:
                        self._candidates.pop(str(row["discovery_id"]), None)
                        self._owner = None
                    await self._record_disconnect(device_id)
                else:
                    poller = self._polling_tasks.get(device_id)
                    if (
                        action == "connect"
                        and self._connected_device == device_id
                        and self.adapter.is_connected
                        and poller is not None
                        and not poller.done()
                        and not poller.cancelling()
                    ):
                        self._finish(operation)
                        return
                    await self.telemetry.heartbeat_expected(device_id)
                    if action == "reconnect":
                        set_stage("disconnect")
                        await self._release_link(device_id)
                        async with self._io_lock:
                            identity = row.get("identity")
                            if isinstance(identity, str):
                                # Bleak may have disconnected its client while BlueZ still
                                # owns the registered link. Release only that identity
                                # before resolving a fresh discovery candidate.
                                set_stage("bluez_release")
                                await self.adapter.recover_registered(identity)
                    else:
                        await self._stop_polling(device_id)
                    # Discovery replaces the adapter's candidate cache. Keep resolution and
                    # connection atomic so background scans cannot invalidate the selection.
                    async with self._io_lock:
                        set_stage("discovery")
                        # A BLEDevice resolved before disconnect can refer to an obsolete
                        # BlueZ object. Re-resolve reconnects; explicit Disconnect also
                        # invalidates its cached candidate before the next Connect.
                        candidate = (
                            None
                            if action == "reconnect" and row.get("identity") is not None
                            else self._candidates.get(str(row["discovery_id"]))
                        )
                        if candidate is None:
                            candidates = await self.adapter.discover(self.scan_duration)
                            self._remember_candidates(candidates)
                            identity = row.get("identity")
                            if identity is not None:
                                candidate = next(
                                    (item for item in candidates if item._identity == identity),
                                    None,
                                )
                            if candidate is None and isinstance(identity, str):
                                set_stage("bluez_release")
                                released = await self.adapter.recover_registered(identity)
                                if released:
                                    set_stage("rediscovery")
                                    candidates = await self.adapter.discover(self.scan_duration)
                                    self._remember_candidates(candidates)
                                    candidate = next(
                                        (item for item in candidates if item._identity == identity),
                                        None,
                                    )
                            if candidate is None:
                                set_stage("registered_identity_missing")
                                raise StateConflictError(
                                    "registered identity not found; legacy registrations require "
                                    "a fresh scan and explicit selection"
                                )
                            self.store.update_device(
                                device_id, {"discovery_id": candidate.discovery_id}
                            )
                        machine = ConnectionStateMachine()
                        machine.discovered()
                        machine.request_connect(force=action == "reconnect")
                        machine.transition(ConnectionState.INITIALISING)
                        self.store.update_device(
                            device_id, {"observed_state": machine.observed.value}
                        )
                        await self.telemetry.connection(device_id, machine.observed.value)
                        set_stage("connect_initialise")
                        connection_started = True
                        initialised_at = await self.adapter.connect(candidate)
                        machine.transition(ConnectionState.CONNECTED)
                        self.store.update_device(
                            device_id, {"observed_state": machine.observed.value}
                        )
                        await self.telemetry.connection(device_id, machine.observed.value)
                        if initialised_at is not None:
                            await self.telemetry.communication_succeeded(
                                device_id,
                                initialised_at,
                                self.adapter.source,
                                monotonic_at=monotonic(),
                            )
                        set_stage("initial_read")
                        snapshot = await self.adapter.read_snapshot()
                        if not self.adapter.is_connected:
                            raise AdapterError("BLE connection dropped during initial snapshot")
                    if recovering and (
                        device_id in self._deleting or self._active_operation(device_id)
                    ):
                        # Mark cancellation before cleanup so an administrative waiter
                        # does not inject another cancellation during link release.
                        task = asyncio.current_task()
                        assert task is not None
                        task.cancel()
                        await asyncio.sleep(0)
                    set_stage("record_snapshot")
                    valid = await self.telemetry.record(device_id, snapshot)
                    self._connected_device = device_id
                    self.last_error = None
                    self.last_failure_stage = None
                    self.last_failure_type = None
                    self.last_failure_detail = None
                    machine.transition(ConnectionState.POLLING)
                    self._start_polling(device_id)
                    observed = machine.observed.value if valid else "degraded"
                    self.store.update_device(device_id, {"observed_state": observed})
                    await self.telemetry.connection(device_id, observed)
        except asyncio.CancelledError:
            if connection_started:
                await self._cleanup_connection_attempt(device_id)
            operation.update(
                {
                    "status": "failed",
                    "error_code": "interrupted",
                    "updated_at": utc_now().isoformat(),
                }
            )
            self.store.save_operation(operation)
            raise
        except Exception as exc:
            if connection_started:
                await self._cleanup_connection_attempt(device_id)
            self.last_error = "device_operation_failed"
            self.last_failure_stage = stage
            self.last_failure_type = type(exc).__name__
            self.last_failure_detail = (
                "device operation deadline exceeded"
                if deadline.expired()
                else _safe_failure_detail(exc)
            )
            logging.getLogger(__name__).warning(
                json.dumps(
                    {
                        "event": "device_operation_failed",
                        "deviceId": device_id,
                        "operationId": operation["operation_id"],
                        "attemptSeconds": round(monotonic() - started, 3),
                        "stage": stage,
                        "failureType": self.last_failure_type,
                        "failureDetail": self.last_failure_detail,
                    }
                )
            )
            if action == "disconnect":
                await self._record_disconnect(device_id)
            else:
                observed = "degraded" if self.adapter.is_connected else "backoff"
                self.store.update_device(device_id, {"observed_state": observed})
                await self.telemetry.connection(device_id, observed)
            self._finish(operation, exc)
            if action != "disconnect" and not recovering:
                self._schedule_recovery(device_id)
            return
        finally:
            self._connection_progress.pop(operation_id, None)
        self._finish(operation)

    async def close(self) -> None:
        self._closing = True
        tasks = self._tasks.union(self._recoveries.values(), self._polling_tasks.values())
        if self._discovery_task is not None:
            tasks.add(self._discovery_task)
        self._recoveries.clear()
        self._polling_tasks.clear()
        for task in tasks:
            if not task.cancelling():
                task.cancel()
        drained = not tasks or await self._drain_shutdown_tasks(tasks)
        # Cancellation cleanup may schedule its final telemetry event after the initial snapshot.
        events = self._tasks - tasks
        for task in events:
            task.cancel()
        if events:
            await self._drain_shutdown_tasks(events)
        self.store.interrupt_operations(utc_now().isoformat())
        if not drained:
            await self.telemetry.close()
            return
        disconnect = asyncio.create_task(self.adapter.disconnect())
        await self._drain_shutdown_tasks({disconnect})
        device_id = self._owner or self._connected_device
        if device_id is not None:
            observed = "degraded" if self.adapter.is_connected else "disconnected"
            await self.telemetry.connection(device_id, observed)
            self.store.update_device(device_id, {"observed_state": observed})
            if observed == "degraded":
                await self.telemetry.mark_stale(force_device=device_id, reason="shutdown")
        await self.telemetry.close()

    async def _drain_shutdown_tasks(self, tasks: set[asyncio.Task[None]]) -> bool:
        def consume(task: asyncio.Task[None]) -> None:
            if not task.cancelled():
                task.exception()

        done, pending = await asyncio.wait(tasks, timeout=self.shutdown_timeout)
        for task in done:
            consume(task)
        if pending:
            logging.getLogger(__name__).warning(
                '{"event":"device_shutdown_deadline","pendingTasks":%d}', len(pending)
            )
            for task in pending:
                if not task.cancelling():
                    task.cancel()
                task.add_done_callback(consume)
        return not pending

    async def _stop_recovery(self, device_id: str) -> None:
        task = self._recoveries.get(device_id)
        if task is not None:
            if not task.cancelling():
                task.cancel()
            await asyncio.shield(asyncio.gather(task, return_exceptions=True))

    def _recovery_allowed(self, device_id: str) -> bool:
        row = self.store.device(device_id)
        return bool(
            not self._closing
            and self._owner == device_id
            and device_id not in self._deleting
            and not self._active_operation(device_id)
            and row
            and self.matches_adapter(row)
            and row["auto_reconnect"]
            and row["desired_state"] == "connected"
        )

    def _resume_recovery(self, device_id: str) -> None:
        poller = self._polling_tasks.get(device_id)
        if poller is None or poller.done() or poller.cancelling():
            self._schedule_recovery(device_id, immediate=True)

    def _schedule_recovery(self, device_id: str, *, immediate: bool = False) -> None:
        if device_id in self._recoveries or not self._recovery_allowed(device_id):
            return
        task = asyncio.create_task(self._recover(device_id, immediate))
        self._recoveries[device_id] = task

        def discard(done: asyncio.Task[None]) -> None:
            if self._recoveries.get(device_id) is done:
                self._recoveries.pop(device_id, None)
                if done.cancelled():
                    self._resume_recovery(device_id)

        task.add_done_callback(discard)

    async def _recover(self, device_id: str, immediate: bool) -> None:
        backoff = self._backoffs.setdefault(device_id, BackoffPolicy())
        while self._recovery_allowed(device_id):
            if not immediate:
                delay = backoff.next_delay()
                logging.getLogger(__name__).info(
                    '{"event":"device_recovery_backoff","deviceId":"%s","delaySeconds":%s}',
                    device_id,
                    delay,
                )
                await self._sleep(delay)
            if not self._recovery_allowed(device_id):
                return
            immediate = False
            operation = self._new_operation("reconnect", device_id)
            self._recovery_attempts.add(device_id)
            self._recovery_attempt_count += 1
            try:
                await self._execute_connection(operation, device_id, "reconnect", recovering=True)
            finally:
                self._recovery_attempts.remove(device_id)
            if operation["status"] == "succeeded":
                return

    def _start_polling(self, device_id: str) -> None:
        previous = self._polling_tasks.pop(device_id, None)
        if previous is not None:
            previous.cancel()
        task = asyncio.create_task(self._poll(device_id))
        self._polling_tasks[device_id] = task

        def discard(completed: asyncio.Task[None]) -> None:
            if self._polling_tasks.get(device_id) is completed:
                self._polling_tasks.pop(device_id, None)
            if not completed.cancelled() and completed.exception() is not None:
                self.last_error = "polling_task_failed"
                self._schedule_recovery(device_id)

        task.add_done_callback(discard)

    async def _stop_polling(self, device_id: str) -> None:
        task = self._polling_tasks.pop(device_id, None)
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _poll(self, device_id: str) -> None:
        failures = 0
        last_valid = self._clock()
        stable_since = last_valid
        while self._connected_device == device_id:
            await self._sleep(self.poll_interval)
            if self._connected_device != device_id:
                return
            try:
                async with self._io_lock:
                    snapshot = await self.adapter.read_snapshot()
            except Exception:
                failures += 1
            else:
                if await self.telemetry.record(device_id, snapshot):
                    failures = 0
                    last_valid = self._clock()
                    self.store.update_device(device_id, {"observed_state": "polling"})
                    await self.telemetry.connection(device_id, "polling")
                    if self._clock() - stable_since >= self.stable_after:
                        self._backoffs.setdefault(device_id, BackoffPolicy()).reset()
                else:
                    failures += 1
            if failures:
                self._poll_failure_count += 1
                stable_since = self._clock()
                if failures >= self.degraded_after:
                    self.store.update_device(device_id, {"observed_state": "degraded"})
                    await self.telemetry.connection(device_id, "degraded")
            if not self.adapter.is_connected or self._clock() - last_valid >= self.reconnect_after:
                self.last_error = "device_read_failed"
                self.store.update_device(device_id, {"observed_state": "backoff"})
                await self.telemetry.connection(device_id, "backoff")
                self._schedule_recovery(device_id)
                return

    def diagnostics(self) -> dict[str, object]:
        return {
            "stopping": self._closing,
            "uptimeSeconds": max(0, self._clock() - self._started_at),
            "recoveryAttempts": self._recovery_attempt_count,
            "pollFailures": self._poll_failure_count,
            "connectionProgress": [
                {
                    "operationId": operation_id,
                    "deviceId": device_id,
                    "stage": stage,
                    "stageSeconds": round(monotonic() - started, 3),
                }
                for operation_id, (device_id, stage, started) in self._connection_progress.items()
            ],
            "connected": self.adapter.is_connected,
            "pollingTasks": len(self._polling_tasks),
            "recoveryTasks": len(self._recoveries),
            "pendingOperations": len(self._tasks),
            "errorCode": self.last_error,
            "failureStage": self.last_failure_stage,
            "failureType": self.last_failure_type,
            "failureDetail": self.last_failure_detail,
            "discoveryErrorCode": self.discovery_error,
        }

    def snapshot(self, device_id: str) -> dict[str, object]:
        # No await: all views are read from the same event-loop state.
        return {
            "device": self.device(device_id),
            "probes": self.telemetry.probes(device_id),
            "battery": self.telemetry.battery(device_id),
            "sessionId": self.telemetry.events.session_id,
        }

    def probes(self, device_id: str) -> list[dict[str, object]]:
        self.device(device_id)
        return self.telemetry.probes(device_id)

    def battery(self, device_id: str) -> dict[str, object] | None:
        self.device(device_id)
        return self.telemetry.battery(device_id)

    def operations(self) -> list[dict[str, object]]:
        return [_operation_view(row) for row in self.store.operations()]

    def operation(self, operation_id: str) -> dict[str, object]:
        row = self.store.operation(operation_id)
        if row is None:
            raise ResourceNotFoundError("operation not found")
        return _operation_view(row)
