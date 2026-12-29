"""Regression coverage for the v1.2.0 reliability review."""

import asyncio
import sys
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pitblu_core import bluez
from pitblu_core.adapters.base import AdapterError
from pitblu_core.adapters.simulated import SimulatedIGrillAdapter
from pitblu_core.api import create_app
from pitblu_core.auth import AdministratorTokens
from pitblu_core.deployment import main as deployment_main
from pitblu_core.events import EventBus, EventType, TelemetryEvent
from pitblu_core.models import (
    DeviceSnapshot,
    DiscoveredDevice,
    ProbeReading,
    TelemetrySource,
    utc_now,
)
from pitblu_core.service import AdministrationService, StateConflictError
from pitblu_core.storage import AdministrativeStore
from pitblu_core.telemetry import TelemetryState


async def until(predicate: Callable[[], bool]) -> None:
    async with asyncio.timeout(2):
        while not predicate():
            await asyncio.sleep(0.001)


async def register(service: AdministrationService, *, auto: bool = False) -> str:
    op = str(service.start_scan(1)["operationId"])
    await until(lambda: service.operation(op)["status"] == "succeeded")
    candidate = next(iter(service._candidates))
    return str(service.register(candidate, None, auto)["deviceId"])


async def connect(service: AdministrationService, device_id: str) -> None:
    op = str(service.start_connection_operation(device_id, "connect")["operationId"])
    await until(lambda: service.operation(op)["status"] == "succeeded")


def test_b01_reenable_reconnect_after_link_loss() -> None:
    async def exercise() -> None:
        adapter = SimulatedIGrillAdapter(clock=utc_now)
        store = AdministrativeStore()
        service = AdministrationService(adapter, store, poll_interval=0.001)
        try:
            device = await register(service)
            await connect(service, device)
            adapter.set_connection_available(False)
            await until(lambda: service.device(device)["observedState"] == "backoff")
            await until(lambda: not service._polling_tasks)
            assert not service._recoveries
            adapter.set_connection_available(True)
            service.patch_device(device, None, True, update_friendly_name=False)
            await until(lambda: service.device(device)["observedState"] == "polling")
            assert service.probes(device)[0]["fresh"] is True
            assert service.diagnostics()["recoveryAttempts"] == 1
        finally:
            await service.close()
            store.close()

    asyncio.run(exercise())


def test_b02_failed_snapshot_never_emits_polling_and_b07_presence_unknown() -> None:
    class FailingAdapter(SimulatedIGrillAdapter):
        failed = True

        async def read_snapshot(self) -> DeviceSnapshot:
            snapshot = await super().read_snapshot()
            if not self.failed:
                return snapshot
            return replace(
                snapshot,
                probes=tuple(
                    replace(
                        p,
                        available=False,
                        present=False,
                        temperature_c=None,
                        error_code="read_failed",
                    )
                    for p in snapshot.probes
                ),
                successful_communication_at=None,
                successful_communication_monotonic=None,
            )

    async def exercise() -> None:
        adapter = FailingAdapter(clock=utc_now)
        store = AdministrativeStore()
        service = AdministrationService(adapter, store, poll_interval=0.001)
        try:
            device = await register(service)
            await connect(service, device)
            assert service.device(device)["observedState"] == "degraded"
            events = service.telemetry.events.recent()
            assert not any(
                e.type == EventType.DEVICE_CONNECTION and e.data["state"] == "polling"
                for e in events
            )
            assert service.probes(device)[0]["presence"] == "unknown"
            assert all(
                e.data["presence"] == "unknown"
                for e in events
                if e.type == EventType.PROBE_AVAILABILITY
            )
            adapter.failed = False
            adapter.configure_probe(1, present=False)
            await until(lambda: service.device(device)["observedState"] == "polling")
            assert service.probes(device)[0]["presence"] == "absent"
            connection = [
                e
                for e in service.telemetry.events.recent()
                if e.type == EventType.DEVICE_CONNECTION
            ][-1]
            assert connection.data["state"] == "polling"
        finally:
            await service.close()
            store.close()

    asyncio.run(exercise())


def test_b03_no_manual_or_background_scan_during_monitoring() -> None:
    class CountingAdapter(SimulatedIGrillAdapter):
        scans = 0

        async def discover(self, duration: float) -> tuple[DiscoveredDevice, ...]:
            self.scans += 1
            return await super().discover(duration)

    async def exercise() -> None:
        adapter = CountingAdapter(clock=utc_now)
        store = AdministrativeStore()
        service = AdministrationService(
            adapter,
            store,
            poll_interval=0.002,
            connected_scan_interval=0.002,
            missing_scan_interval=0.002,
        )
        try:
            device = await register(service)
            await connect(service, device)
            # The discovery worker is started directly to avoid replaying startup
            # restoration against an already-active service.
            service._discovery_task = asyncio.create_task(service._discovery_loop())
            with pytest.raises(StateConflictError, match="disconnect"):
                service.start_scan(60)
            before = adapter.scans
            await asyncio.sleep(0.02)
            assert adapter.scans == before
            assert int(str(service.probes(device)[0]["sequence"])) > 1
        finally:
            await service.close()
            store.close()

    asyncio.run(exercise())


def test_b04_monotonic_freshness_survives_wall_clock_corrections() -> None:
    async def exercise() -> None:
        tick = 100.0
        now = datetime(2026, 12, 13, tzinfo=UTC)
        state = TelemetryState(EventBus(), clock=lambda: now, monotonic_clock=lambda: tick)

        def snapshot(sequence: int) -> DeviceSnapshot:
            return DeviceSnapshot(
                "igrill-v202",
                (
                    ProbeReading(
                        1,
                        True,
                        True,
                        20.0,
                        now,
                        sequence,
                        TelemetrySource.PHYSICAL,
                        observed_monotonic=tick,
                    ),
                ),
                60,
                True,
                now,
                sequence,
                TelemetrySource.PHYSICAL,
                successful_communication_at=now,
                observed_monotonic=tick,
                successful_communication_monotonic=tick,
            )

        try:
            first = snapshot(1)
            assert await state.record("device", first)
            now -= timedelta(hours=4)
            tick += 5
            second = snapshot(2)
            assert await state.record("device", second)
            assert state.heartbeat("device", desired_state="connected")["fresh"] is True
            assert (
                state.heartbeat("device", desired_state="connected")[
                    "lastSuccessfulCommunicationAt"
                ]
                == now.isoformat()
            )
            assert not await state.record("device", first)  # old sequence, not UTC
            now += timedelta(days=1)
            tick += 14
            assert await state.mark_stale() == ()
            assert state.probes("device")[0]["fresh"] is True
            tick += 1
            assert await state.mark_stale() == ("device",)
            assert state.probes("device")[0]["temperatureC"] is None
        finally:
            await state.close()

    asyncio.run(exercise())


def test_b05_missing_bluez_record_is_not_a_release_confirmation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    identity = "AA:BB:CC:DD:EE:FF"

    async def missing(action: str, device: str) -> bytes:
        assert (action, device) == ("info", identity)
        raise bluez.RegisteredDeviceMissing("registered-device BlueZ record missing")

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(bluez, "_command", missing)
    assert not asyncio.run(bluez.release_registered_connection(identity))
    assert not asyncio.run(bluez.release_registered_connection(identity, confirm_disconnected=True))

    async def failure(action: str, device: str) -> bytes:
        raise AdapterError("registered-device BlueZ command failed")

    monkeypatch.setattr(bluez, "_command", failure)
    with pytest.raises(AdapterError, match="command failed"):
        asyncio.run(bluez.release_registered_connection(identity))


def test_b06_sse_overflow_signals_resync_and_ends_stream() -> None:
    async def exercise() -> None:
        bus = EventBus(subscriber_queue_size=1)
        stream = bus.stream()

        async def publish(sequence: int) -> None:
            await bus.publish(
                TelemetryEvent(
                    type=EventType.PROBE_TEMPERATURE,
                    sequence=sequence,
                    source=TelemetrySource.SIMULATED,
                    device_id="device",
                    probe=1,
                    data={"temperatureC": 20.0},
                )
            )

        try:
            first = asyncio.ensure_future(anext(stream))
            await asyncio.sleep(0)
            await publish(1)
            assert "probe.temperature" in await first
            await publish(2)
            await publish(3)
            assert await anext(stream) == "event: resync.required\ndata: {}\n\n"
            with pytest.raises(StopAsyncIteration):
                await anext(stream)
        finally:
            await stream.aclose()  # type: ignore[attr-defined]

    asyncio.run(exercise())


def test_b09_preflight_port_uses_runtime_configuration(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    database = tmp_path / "state.sqlite3"
    store = AdministrativeStore(database)
    AdministratorTokens(store).bootstrap()
    store.close()
    config = tmp_path / "config.yaml"
    config.write_text("server:\n  port: 9001\n", encoding="utf-8")
    monkeypatch.setenv("PITBLU_CONFIG_FILE", str(config))
    monkeypatch.setenv("PITBLU_SERVER__PORT", "9002")
    monkeypatch.setattr("sys.argv", ["pitblu-state", "runtime-port", str(database)])
    deployment_main()
    assert capsys.readouterr().out.strip() == "9002"
    shell = (Path(__file__).parents[1] / "deploy/manage.sh").read_text()
    assert "systemd-run --quiet --wait --pipe --collect" in shell
    assert '--property="EnvironmentFile=-$config/environment"' in shell


def test_discovery_selection_survives_scan_and_expires() -> None:
    async def exercise() -> None:
        tick = 0.0
        store = AdministrativeStore()
        service = AdministrationService(
            SimulatedIGrillAdapter(clock=utc_now), store, clock=lambda: tick
        )
        candidate = DiscoveredDevice("old", "iGrill", "igrill-v202", -50, _identity="id")
        try:
            service._remember_candidates((candidate,))
            service._remember_candidates((replace(candidate, discovery_id="new"),))
            assert service._selection("old") == candidate
            assert service.register("old", None, False)["deviceId"] == "igrill"
            tick = 301
            assert service._selection("old") is None
            assert service._selection("new") is None
        finally:
            await service.close()
            store.close()

    asyncio.run(exercise())


def test_atomic_snapshot_route_and_diagnostics() -> None:
    store = AdministrativeStore()
    try:
        token = AdministratorTokens(store).bootstrap()
        with TestClient(
            create_app(adapter=SimulatedIGrillAdapter(clock=utc_now), store=store),
            headers={"Authorization": "Bearer " + token},
        ) as api:
            operation: dict[str, Any] = api.post("/api/v1/scans", json={}).json()
            for _ in range(100):
                scan = api.get(f"/api/v1/scans/{operation['operationId']}").json()
                if scan["status"] == "succeeded":
                    break
            device = api.post(
                "/api/v1/devices",
                json={
                    "discoveryId": scan["devices"][0]["discoveryId"],
                },
            ).json()
            result = api.get(f"/api/v1/devices/{device['deviceId']}/snapshot").json()
            assert result["device"]["deviceId"] == device["deviceId"]
            assert result["probes"] == [] and result["battery"] is None
            status = api.get("/api/v1/diagnostics").json()
            assert status["deviceRuntime"]["uptimeSeconds"] >= 0
            assert result["sessionId"] == status["sessionId"]
    finally:
        store.close()
