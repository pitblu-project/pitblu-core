import asyncio
from collections.abc import Callable
from datetime import datetime
from types import SimpleNamespace
from typing import Literal, cast

import pytest

from pitblu_core.adapters.base import AdapterError
from pitblu_core.adapters.igrill_v202 import BleakIGrillV202Adapter
from pitblu_core.adapters.simulated import SimulatedIGrillAdapter
from pitblu_core.events import EventType
from pitblu_core.models import DeviceSnapshot, DiscoveredDevice, utc_now
from pitblu_core.protocol import (
    BATTERY_LEVEL_UUID,
    DEVICE_CHALLENGE_UUID,
    V202_TEMPERATURE_SERVICE_UUID,
)
from pitblu_core.service import AdministrationService, ResourceNotFoundError, StateConflictError
from pitblu_core.storage import AdministrativeStore


class _Client:
    def __init__(
        self,
        native: SimpleNamespace,
        *,
        disconnected_callback: Callable[["_Client"], None],
        **_kwargs: object,
    ) -> None:
        self.native = native
        self.callback = disconnected_callback
        self.services = [SimpleNamespace(uuid=V202_TEMPERATURE_SERVICE_UUID)]
        self.is_connected = False
        self.read_started = asyncio.Event()
        self.release_started = asyncio.Event()
        self.disconnect_calls = 0

    async def connect(self) -> None:
        self.is_connected = True

    async def disconnect(self) -> None:
        self.release_started.set()
        self.disconnect_calls += 1
        if self.native.release_gate is not None:
            await self.native.release_gate.wait()
        if self.native.disconnect_mode == "raise":
            raise RuntimeError("synthetic confidential transport detail")
        if self.native.disconnect_mode == "timeout":
            await asyncio.Event().wait()
        self.is_connected = False
        if self.native.disconnect_mode == "released_error":
            raise RuntimeError("synthetic detail received after release")

    async def write_gatt_char(self, _uuid: str, _payload: bytes, *, response: bool) -> None:
        assert response

    async def read_gatt_char(self, uuid: str) -> bytes:
        if uuid == DEVICE_CHALLENGE_UUID:
            return bytes(16)
        if uuid == BATTERY_LEVEL_UUID:
            self.read_started.set()
            if self.native.read_gate is not None:
                await self.native.read_gate.wait()
            return bytes([60])
        return int(self.native.temperature).to_bytes(2, "little") + b"\x80"


class _Scanner:
    def __init__(self, native: list[SimpleNamespace]) -> None:
        self.native = native

    async def discover(self, *, timeout: float, return_adv: bool) -> dict[str, object]:
        assert timeout > 0 and return_adv
        return {
            native.address: (
                native,
                SimpleNamespace(local_name=native.name, service_uuids=[], rssi=-50),
            )
            for native in self.native
        }


class _Adapter(BleakIGrillV202Adapter):
    def __init__(self) -> None:
        self.native = [
            SimpleNamespace(
                name=f"iGrill_V202-Test-{number}",
                address=f"fixture-{number}",
                temperature=temperature,
                read_gate=None,
                release_gate=None,
                disconnect_mode=None,
            )
            for number, temperature in enumerate((20, 80))
        ]
        self.clients: asyncio.Queue[_Client] = asyncio.Queue()
        self.releases: list[str] = []
        self.released = False
        super().__init__(
            scanner=_Scanner(self.native), client_factory=self._make_client, disconnect_timeout=0.05
        )

    def _make_client(
        self,
        native: SimpleNamespace,
        *,
        disconnected_callback: Callable[[_Client], None],
        **kwargs: object,
    ) -> _Client:
        client = _Client(native, disconnected_callback=disconnected_callback, **kwargs)
        self.clients.put_nowait(client)
        return client

    async def recover_registered(self, identity: str) -> bool:
        self.releases.append(identity)
        return self.released

    def use_fake_bluez(self, monkeypatch: pytest.MonkeyPatch) -> None:
        async def release(identity: str, *, confirm_disconnected: bool = False) -> bool:
            assert confirm_disconnected
            return await self.recover_registered(identity)

        monkeypatch.setattr(
            "pitblu_core.adapters.igrill_v202.release_registered_connection", release
        )


async def _until(predicate: Callable[[], bool]) -> None:
    async with asyncio.timeout(2):
        while not predicate():
            await asyncio.sleep(0)


async def _register(service: AdministrationService, *, auto: bool = True) -> list[str]:
    operation_id = str(service.start_scan(1)["operationId"])
    await _until(lambda: service.operation(operation_id)["status"] == "succeeded")
    candidates = cast("list[dict[str, object]]", service.scan_result(operation_id)["devices"])
    return [
        str(service.register(str(item["discoveryId"]), None, auto)["deviceId"])
        for item in candidates
    ]


async def _command(
    service: AdministrationService, device_id: str, action: Literal["connect", "disconnect"]
) -> dict[str, object]:
    operation_id = str(service.start_connection_operation(device_id, action)["operationId"])
    await _until(lambda: service.operation(operation_id)["status"] in {"succeeded", "failed"})
    return service.operation(operation_id)


def test_delete_during_startup_recovery_releases_first_identity_before_second_connects() -> None:
    async def exercise() -> None:
        adapter = _Adapter()
        adapter.native[0].read_gate = asyncio.Event()
        adapter.native[0].release_gate = asyncio.Event()
        store = AdministrativeStore()
        service = AdministrationService(adapter, store)
        try:
            first_id, second_id = await _register(service)
            store.update_device(first_id, {"desired_state": "connected"})
            await service.start()
            async with asyncio.timeout(2):
                first_client = await adapter.clients.get()
                await first_client.read_started.wait()
                assert first_client.native is adapter.native[0]
                assert first_client.is_connected
                deletion = asyncio.create_task(service.delete_device(first_id))
                await first_client.release_started.wait()
                assert not deletion.done()
                assert service.device(first_id)["desiredState"] == "disconnected"
                with pytest.raises(StateConflictError, match="owned"):
                    service.start_connection_operation(second_id, "connect")
                with pytest.raises(StateConflictError, match="deletion"):
                    service.start_connection_operation(first_id, "connect")
                with pytest.raises(StateConflictError, match="deletion"):
                    service.patch_device(first_id, None, False)
                adapter.native[0].release_gate.set()
                await deletion
                assert not first_client.is_connected
                with pytest.raises(ResourceNotFoundError):
                    service.device(first_id)
                assert not adapter.is_connected
                assert (await _command(service, second_id, "connect"))["status"] == "succeeded"
                second_client = await adapter.clients.get()
                assert second_client.native is adapter.native[1]
            assert service.probes(second_id)[0]["temperatureC"] == 80
            events = [
                event
                for event in service.telemetry.events.recent()
                if event.type == EventType.PROBE_TEMPERATURE
            ]
            assert events
            assert {(event.device_id, event.data["temperatureC"]) for event in events} == {
                (second_id, 80)
            }
        finally:
            await service.close()
            store.close()

    asyncio.run(exercise())


def test_adapter_checks_identity_and_ignores_an_old_clients_disconnect_callback() -> None:
    async def exercise() -> None:
        adapter = _Adapter()
        first, second = await adapter.discover(1)
        await adapter.connect(first)
        first_client = adapter.clients.get_nowait()
        rediscovered_first, _ = await adapter.discover(1)
        assert await adapter.connect(rediscovered_first) is None
        assert adapter.clients.empty()
        with pytest.raises(AdapterError, match="another device"):
            await adapter.connect(second)
        assert (await adapter.read_snapshot()).probes[0].temperature_c == 20
        await adapter.disconnect()
        _, second = await adapter.discover(1)
        await adapter.connect(second)
        first_client.callback(first_client)
        assert (await adapter.read_snapshot()).probes[0].temperature_c == 80
        await adapter.disconnect()

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("failure", "detail"),
    [("raise", "BLE connection could not be released"), ("timeout", "BLE disconnect timed out")],
)
def test_failed_admin_disconnect_retains_link_for_retry(
    failure: str, detail: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def exercise() -> None:
        adapter = _Adapter()
        adapter.use_fake_bluez(monkeypatch)
        store = AdministrativeStore()
        service = AdministrationService(adapter, store)
        try:
            first_id, second_id = await _register(service)
            assert (await _command(service, first_id, "connect"))["status"] == "succeeded"
            client = adapter.clients.get_nowait()
            client.native.disconnect_mode = failure
            failed = await _command(service, first_id, "disconnect")
            assert (failed["status"], failed["errorCode"]) == ("failed", "device_operation_failed")
            assert service.diagnostics()["failureDetail"] == detail
            assert service.diagnostics()["pollingTasks"] == 0
            assert service.diagnostics()["connected"] is True
            assert service.device(first_id)["desiredState"] == "disconnected"
            assert service.device(first_id)["observedState"] == "degraded"
            assert service.probes(first_id)[0]["available"] is False
            assert adapter.releases == [client.native.address]
            with pytest.raises(StateConflictError, match="owned"):
                service.start_connection_operation(second_id, "connect")
            client.native.disconnect_mode = None
            assert (await _command(service, first_id, "disconnect"))["status"] == "succeeded"
            assert client.disconnect_calls == 2
            assert not client.is_connected
            assert service.device(first_id)["observedState"] == "disconnected"
            assert (await _command(service, second_id, "connect"))["status"] == "succeeded"
        finally:
            await service.close()
            store.close()

    asyncio.run(exercise())


@pytest.mark.parametrize("use_fallback", [False, True])
def test_admin_disconnect_succeeds_only_after_bleak_or_bluez_confirms_release(
    use_fallback: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def exercise() -> None:
        adapter = _Adapter()
        adapter.use_fake_bluez(monkeypatch)
        store = AdministrativeStore()
        service = AdministrationService(adapter, store)
        try:
            device_id, _ = await _register(service)
            assert (await _command(service, device_id, "connect"))["status"] == "succeeded"
            client = adapter.clients.get_nowait()
            client.native.disconnect_mode = "raise" if use_fallback else "released_error"
            adapter.released = use_fallback
            assert (await _command(service, device_id, "disconnect"))["status"] == "succeeded"
            assert not adapter.is_connected
            assert service.device(device_id)["desiredState"] == "disconnected"
            assert service.device(device_id)["observedState"] == "disconnected"
            assert adapter.releases == ([client.native.address] if use_fallback else [])
        finally:
            await service.close()
            store.close()

    asyncio.run(exercise())


def test_delete_keeps_registration_when_release_cannot_be_confirmed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def exercise() -> None:
        adapter = _Adapter()
        adapter.use_fake_bluez(monkeypatch)
        store = AdministrativeStore()
        service = AdministrationService(adapter, store)
        try:
            device_id, other_id = await _register(service)
            assert (await _command(service, device_id, "connect"))["status"] == "succeeded"
            client = adapter.clients.get_nowait()
            client.native.disconnect_mode = "raise"
            with pytest.raises(StateConflictError, match="could not be released"):
                await service.delete_device(device_id)
            assert service.device(device_id)["observedState"] == "degraded"
            assert service.device(device_id)["desiredState"] == "disconnected"
            assert adapter.is_connected
            with pytest.raises(StateConflictError, match="owned"):
                service.start_connection_operation(other_id, "connect")
            client.native.disconnect_mode = None
            await service.delete_device(device_id)
            assert not adapter.is_connected
            with pytest.raises(ResourceNotFoundError):
                service.device(device_id)
        finally:
            await service.close()
            store.close()

    asyncio.run(exercise())


def test_delete_before_heartbeat_registration_does_not_resurrect_device() -> None:
    async def exercise() -> None:
        store = AdministrativeStore()
        service = AdministrationService(SimulatedIGrillAdapter(), store)
        try:
            (device_id,) = await _register(service)
            await service.delete_device(device_id)
            await asyncio.sleep(0)
            assert service.devices() == []
            assert device_id not in service.telemetry._heartbeats
        finally:
            await service.close()
            store.close()

    asyncio.run(exercise())


def test_connect_restores_poller_after_sustained_failures_on_live_link() -> None:
    class Adapter(SimulatedIGrillAdapter):
        fail = False
        reads = 0

        async def read_snapshot(self) -> DeviceSnapshot:
            if self.fail:
                raise AdapterError("synthetic failure")
            self.reads += 1
            return await super().read_snapshot()

    async def exercise() -> None:
        ticks = 0.0
        waits: asyncio.Queue[asyncio.Event] = asyncio.Queue()

        async def sleep(delay: float) -> None:
            nonlocal ticks
            gate = asyncio.Event()
            waits.put_nowait(gate)
            await gate.wait()
            ticks += delay

        adapter = Adapter(clock=utc_now)
        store = AdministrativeStore()
        service = AdministrationService(
            adapter,
            store,
            clock=lambda: ticks,
            sleep=sleep,
            reconnect_after=5,
        )
        try:
            (device_id,) = await _register(service, auto=False)
            assert (await _command(service, device_id, "connect"))["status"] == "succeeded"
            async with asyncio.timeout(2):
                gate = await waits.get()
                adapter.fail = True
                gate.set()
                await _until(lambda: service.diagnostics()["pollingTasks"] == 0)
                assert adapter.is_connected
                assert service.device(device_id)["observedState"] == "backoff"
                assert service.diagnostics()["recoveryTasks"] == 0

                adapter.fail = False
                assert (await _command(service, device_id, "connect"))["status"] == "succeeded"
                gate = await waits.get()
                assert service.diagnostics()["pollingTasks"] == 1
                assert adapter.reads == 2
                assert (await _command(service, device_id, "connect"))["status"] == "succeeded"
                assert service.diagnostics()["pollingTasks"] == 1
                assert adapter.reads == 2
                gate.set()
                await waits.get()
                assert adapter.reads == 3
                assert service.probes(device_id)[0]["sequence"] == 3
        finally:
            await service.close()
            store.close()

    asyncio.run(exercise())


def test_disabling_reconnection_cancels_wait_and_rechecks_before_attempt() -> None:
    class Adapter(SimulatedIGrillAdapter):
        attempts = 0

        async def connect(self, device: DiscoveredDevice) -> datetime | None:
            self.attempts += 1
            return await super().connect(device)

    async def exercise() -> None:
        waiting = asyncio.Event()
        cancelled = asyncio.Event()
        resume = asyncio.Event()

        async def sleep(_delay: float) -> None:
            waiting.set()
            try:
                await resume.wait()
            except asyncio.CancelledError:
                cancelled.set()
                await resume.wait()

        adapter = Adapter(clock=utc_now)
        store = AdministrativeStore()
        service = AdministrationService(adapter, store, sleep=sleep)
        try:
            (device_id,) = await _register(service)
            adapter.set_connection_available(False)
            assert (await _command(service, device_id, "connect"))["status"] == "failed"
            async with asyncio.timeout(2):
                await waiting.wait()
                service.patch_device(device_id, None, False)
                await cancelled.wait()
                adapter.set_connection_available(True)
                resume.set()
                await _until(lambda: service.diagnostics()["recoveryTasks"] == 0)
            assert adapter.attempts == 1
            assert not adapter.is_connected
            assert service.device(device_id)["desiredState"] == "connected"
            assert all(operation["kind"] != "reconnect" for operation in service.operations())
        finally:
            resume.set()
            await service.close()
            store.close()

    asyncio.run(exercise())


def test_disabling_reconnection_leaves_an_already_started_attempt_running() -> None:
    async def exercise() -> None:
        adapter = _Adapter()
        adapter.native[0].read_gate = asyncio.Event()
        store = AdministrativeStore()
        service = AdministrationService(adapter, store)
        try:
            device_id, _ = await _register(service)
            store.update_device(device_id, {"desired_state": "connected"})
            await service.start()
            async with asyncio.timeout(2):
                client = await adapter.clients.get()
                await client.read_started.wait()
                service.patch_device(device_id, None, False)
                adapter.native[0].read_gate.set()
                await _until(lambda: service.diagnostics()["recoveryTasks"] == 0)
            assert service.device(device_id)["automaticReconnection"] is False
            assert service.device(device_id)["observedState"] == "polling"
            assert adapter.is_connected
            assert client.disconnect_calls == 0
            assert (await _command(service, device_id, "connect"))["status"] == "succeeded"
            assert client.disconnect_calls == 0
        finally:
            await service.close()
            store.close()

    asyncio.run(exercise())
