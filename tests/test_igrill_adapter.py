import asyncio
from collections.abc import Callable, Coroutine
from datetime import datetime, timedelta
from typing import Any, ClassVar, TypeVar, cast

import pytest
from fastapi.testclient import TestClient

from pitblu_core.adapters.base import (
    AdapterDisconnectedError,
    AdapterError,
    UnsupportedDeviceError,
)
from pitblu_core.adapters.igrill_v202 import BleakIGrillV202Adapter, _bounded
from pitblu_core.api import create_app
from pitblu_core.auth import AdministratorTokens
from pitblu_core.events import EventBus, EventType
from pitblu_core.models import DiscoveredDevice, TelemetrySource, utc_now
from pitblu_core.protocol import (
    APP_CHALLENGE,
    APP_CHALLENGE_UUID,
    BATTERY_LEVEL_UUID,
    DEVICE_CHALLENGE_UUID,
    DEVICE_RESPONSE_UUID,
    PROBE_TEMPERATURE_UUIDS,
    UNPLUGGED_PROBE,
    V202_TEMPERATURE_SERVICE_UUID,
)
from pitblu_core.service import AdministrationService
from pitblu_core.storage import AdministrativeStore
from pitblu_core.telemetry import TelemetryState

T = TypeVar("T")


def run(coroutine: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coroutine)


class Native:
    def __init__(self, name: str) -> None:
        self.name = name
        self.address = ":".join(["AA", "BB", "CC", "DD", "EE", "FF"])


class Advertisement:
    def __init__(self, local_name: str | None, service_uuids: list[str], rssi: int = -50) -> None:
        self.local_name = local_name
        self.service_uuids = service_uuids
        self.rssi = rssi


class Scanner:
    results: ClassVar[dict[str, tuple[Native, Advertisement]]] = {}

    @classmethod
    async def discover(cls, *, timeout: float, return_adv: bool) -> object:
        assert timeout > 0
        assert return_adv
        return cls.results


class Service:
    def __init__(self, uuid: str) -> None:
        self.uuid = uuid


class Client:
    instances: ClassVar[list["Client"]] = []
    service_uuid: ClassVar[str] = V202_TEMPERATURE_SERVICE_UUID
    challenge: ClassVar[bytes] = bytes(range(16))

    def __init__(self, _native: object, **kwargs: object) -> None:
        self.kwargs = kwargs
        self.is_connected = False
        self.services = [Service(self.service_uuid)]
        self.writes: list[tuple[str, bytes, bool]] = []
        self.callback = kwargs["disconnected_callback"]
        assert callable(self.callback)
        self.__class__.instances.append(self)

    async def connect(self) -> None:
        self.is_connected = True

    async def disconnect(self) -> None:
        self.is_connected = False

    async def write_gatt_char(self, uuid: str, payload: bytes, *, response: bool) -> None:
        self.writes.append((uuid, payload, response))

    async def read_gatt_char(self, uuid: str) -> bytes:
        values = {
            DEVICE_CHALLENGE_UUID: self.challenge,
            BATTERY_LEVEL_UUID: b"\x3c",
            PROBE_TEMPERATURE_UUIDS[0]: bytes.fromhex("140080"),
            PROBE_TEMPERATURE_UUIDS[1]: bytes.fromhex("150080"),
            PROBE_TEMPERATURE_UUIDS[2]: UNPLUGGED_PROBE.to_bytes(2, "little") + b"\x80",
            PROBE_TEMPERATURE_UUIDS[3]: b"x",
        }
        return values[uuid]


def adapter() -> BleakIGrillV202Adapter:
    Client.instances.clear()
    Scanner.results = {
        "supported": (
            Native("iGrill_V202-TEST"),
            Advertisement("iGrill_V202-TEST", []),
        ),
        "service-match": (
            Native("Unknown"),
            Advertisement(None, [V202_TEMPERATURE_SERVICE_UUID.upper()], -60),
        ),
        "unrelated": (Native("Headphones"), Advertisement("Headphones", [])),
    }
    return BleakIGrillV202Adapter(scanner=Scanner, client_factory=Client)


def test_physical_adapter_discovers_connects_reads_and_disconnects() -> None:
    subject = adapter()
    discovered = run(subject.discover(1))
    assert len(discovered) == 2
    assert discovered[0].name == "iGrill_V202-TEST"
    assert discovered[1].name == "Unknown"
    assert "AA:BB" not in repr(discovered[0])
    assert subject.source is TelemetrySource.PHYSICAL

    assert run(subject.connect(discovered[0])) is not None
    assert subject.is_connected
    client = Client.instances[0]
    assert client.kwargs["pair"] is True
    assert client.writes == [
        (APP_CHALLENGE_UUID, APP_CHALLENGE, True),
        (DEVICE_RESPONSE_UUID, bytes(range(16)), True),
    ]
    run(subject.connect(discovered[0]))
    assert len(Client.instances) == 1

    first = run(subject.read_snapshot())
    assert first.sequence == 1
    assert first.battery_percent == 60
    assert [probe.temperature_c for probe in first.probes] == [20.0, 21.0, None, None]
    assert [probe.available for probe in first.probes] == [True, True, True, False]
    assert first.probes[3].error_code == "ProtocolError"
    assert first.successful_communication_at is not None
    assert all(probe.source is TelemetrySource.PHYSICAL for probe in first.probes)
    assert run(subject.read_snapshot()).sequence == 2

    run(subject.disconnect())
    assert not subject.is_connected
    run(subject.disconnect())


def test_adapter_rejects_unknown_or_wrong_model_candidates() -> None:
    subject = adapter()
    with pytest.raises(UnsupportedDeviceError):
        run(subject.connect(DiscoveredDevice("missing", "Unknown", "igrill-v202", None)))
    discovered = run(subject.discover(1))[0]
    wrong = DiscoveredDevice(discovered.discovery_id, discovered.name, "other", None)
    with pytest.raises(UnsupportedDeviceError):
        run(subject.connect(wrong))


def test_adapter_rejects_wrong_service_and_invalid_challenge() -> None:
    class WrongServiceClient(Client):
        service_uuid = "not-v202"

    subject = adapter()
    subject._client_factory = WrongServiceClient
    with pytest.raises(UnsupportedDeviceError, match="does not expose"):
        run(subject.connect(run(subject.discover(1))[0]))
    assert not WrongServiceClient.instances[-1].is_connected

    class BadChallengeClient(Client):
        challenge = b"short"

    subject = adapter()
    subject._client_factory = BadChallengeClient
    with pytest.raises(AdapterError, match="invalid length"):
        run(subject.connect(run(subject.discover(1))[0]))


def test_adapter_handles_battery_failure_and_disconnect_callback() -> None:
    class BatteryFailureClient(Client):
        async def read_gatt_char(self, uuid: str) -> bytes:
            if uuid == BATTERY_LEVEL_UUID:
                raise RuntimeError("battery unavailable")
            return await super().read_gatt_char(uuid)

    subject = adapter()
    subject._client_factory = BatteryFailureClient
    candidate = run(subject.discover(1))[0]
    run(subject.connect(candidate))
    snapshot = run(subject.read_snapshot())
    assert not snapshot.battery_available
    assert snapshot.battery_percent is None
    client = BatteryFailureClient.instances[-1]
    callback = cast("Callable[[object], None]", client.callback)
    callback(client)
    assert not subject.is_connected
    with pytest.raises(AdapterDisconnectedError):
        run(subject.read_snapshot())


def test_failed_gatt_reads_do_not_create_communication_evidence() -> None:
    class ReadFailureClient(Client):
        async def read_gatt_char(self, uuid: str) -> bytes:
            if uuid == DEVICE_CHALLENGE_UUID:
                return await super().read_gatt_char(uuid)
            raise RuntimeError("read unavailable")

    subject = adapter()
    subject._client_factory = ReadFailureClient
    candidate = run(subject.discover(1))[0]
    assert run(subject.connect(candidate)) is not None
    snapshot = run(subject.read_snapshot())
    assert snapshot.successful_communication_at is None
    assert not snapshot.battery_available
    assert not any(probe.available for probe in snapshot.probes)


def test_adapter_and_timeout_validation() -> None:
    subject = adapter()
    with pytest.raises(ValueError, match="positive"):
        BleakIGrillV202Adapter(connect_timeout=0)
    with pytest.raises(ValueError, match="positive"):
        run(subject.discover(0))

    async def slow() -> None:
        await asyncio.sleep(1)

    with pytest.raises(AdapterError, match="timed out"):
        run(_bounded(slow(), 0.001, "test operation"))


def test_battery_cadence_preserves_observation_and_refreshes_after_reconnect() -> None:
    class CountingClient(Client):
        battery_reads = 0

        async def read_gatt_char(self, uuid: str) -> bytes:
            if uuid == BATTERY_LEVEL_UUID:
                self.battery_reads += 1
            return await super().read_gatt_char(uuid)

    subject = adapter()
    subject._client_factory = CountingClient
    ticks = [0.0]
    subject._clock = lambda: ticks[0]
    candidate = run(subject.discover(1))[0]
    run(subject.connect(candidate))
    first = run(subject.read_snapshot())
    ticks[0] = 299
    second = run(subject.read_snapshot())
    assert CountingClient.instances[-1].battery_reads == 1  # type: ignore[attr-defined]
    assert second.battery_observed_at == first.battery_observed_at
    ticks[0] = 300
    run(subject.read_snapshot())
    assert CountingClient.instances[-1].battery_reads == 2  # type: ignore[attr-defined]
    run(subject.disconnect())
    run(subject.connect(candidate))
    run(subject.read_snapshot())
    assert CountingClient.instances[-1].battery_reads == 1  # type: ignore[attr-defined]
    run(subject.disconnect())


def test_invalid_v202_measurements_are_unavailable_in_rest_and_events() -> None:
    class InvalidProbeClient(Client):
        async def read_gatt_char(self, uuid: str) -> bytes:
            probes = dict(
                zip(
                    PROBE_TEMPERATURE_UUIDS,
                    (
                        bytes.fromhex("ffff80"),
                        bytes.fromhex("2d0180"),
                        UNPLUGGED_PROBE.to_bytes(2, "little") + b"\x80",
                        b"\x01",
                    ),
                    strict=True,
                )
            )
            return probes[uuid] if uuid in probes else await super().read_gatt_char(uuid)

    subject = adapter()
    subject._client_factory = InvalidProbeClient
    store = AdministrativeStore()
    try:
        token = AdministratorTokens(store).bootstrap()
        with TestClient(
            create_app(adapter=subject, store=store), headers={"Authorization": "Bearer " + token}
        ) as api:
            scan = api.post("/api/v1/scans", json={}).json()
            for _ in range(50):
                result = api.get(f"/api/v1/scans/{scan['operationId']}").json()
                if result["status"] == "succeeded":
                    break
            else:
                pytest.fail("scan did not complete")
            registration = api.post(
                "/api/v1/devices",
                json={"discoveryId": result["devices"][0]["discoveryId"], "connect": True},
            ).json()
            device_id = registration["device"]["deviceId"]
            operation_id = registration["operation"]["operationId"]
            for _ in range(50):
                operation = api.get(f"/api/v1/operations/{operation_id}").json()
                if operation["status"] == "succeeded":
                    break
            else:
                pytest.fail("connection did not complete")

            probes = api.get(f"/api/v1/devices/{device_id}/probes").json()
            assert [probe["available"] for probe in probes] == [False, False, True, False]
            assert [probe["fresh"] for probe in probes] == [False, False, True, False]
            assert all(not probe["present"] and probe["temperatureC"] is None for probe in probes)
            assert [probe["errorCode"] for probe in probes] == [
                "temperature_out_of_range",
                "temperature_out_of_range",
                None,
                "ProtocolError",
            ]
            events = api.get("/api/v1/events").json()
            assert not any(event["type"] == "probe.temperature" for event in events)
            availability = [event for event in events if event["type"] == "probe.availability"]
            for event, probe in zip(availability, probes, strict=True):
                assert event["probe"] == probe["probe"]
                assert event["data"]["available"] == probe["available"]
                assert event["data"].get("errorCode") == probe["errorCode"]
                assert datetime.fromisoformat(event["observedAt"]) == datetime.fromisoformat(
                    probe["observedAt"]
                )
    finally:
        store.close()


@pytest.mark.parametrize(
    ("healthy_probe", "battery_responds", "polling"),
    [(4, False, True), (1, True, False), (None, False, False)],
    ids=["late-probe-after-timeouts", "early-probe-before-timeouts", "all-reads-time-out"],
)
def test_serial_read_delays_preserve_probe_observation_times_and_poll_health(
    monkeypatch: pytest.MonkeyPatch,
    healthy_probe: int | None,
    battery_responds: bool,
    polling: bool,
) -> None:
    async def exercise() -> None:
        ticks = 0.0
        start = utc_now()

        def now() -> datetime:
            return start + timedelta(seconds=ticks)

        class TimedClient(Client):
            async def read_gatt_char(self, uuid: str) -> bytes:
                nonlocal ticks
                if uuid == DEVICE_CHALLENGE_UUID or (
                    battery_responds and uuid == BATTERY_LEVEL_UUID
                ):
                    return await super().read_gatt_char(uuid)
                if healthy_probe is not None and uuid == PROBE_TEMPERATURE_UUIDS[healthy_probe - 1]:
                    return bytes.fromhex("140080")
                ticks += 5
                raise TimeoutError

        monkeypatch.setattr("pitblu_core.adapters.igrill_v202.utc_now", now)
        subject = adapter()
        subject._client_factory = TimedClient
        subject._clock = lambda: ticks
        candidate = (await subject.discover(1))[0]
        await subject.connect(candidate)
        bus = EventBus()
        telemetry = TelemetryState(bus, clock=now, monotonic_clock=lambda: ticks)
        sleeps = 0

        async def one_cycle(_delay: float) -> None:
            nonlocal sleeps
            sleeps += 1
            if sleeps > 1:
                service._connected_device = None

        store = AdministrativeStore()
        service = AdministrationService(
            subject,
            store,
            telemetry,
            clock=lambda: ticks,
            sleep=one_cycle,
            reconnect_after=14,
            degraded_after=1,
        )
        service._candidates[candidate.discovery_id] = candidate
        device_id = str(service.register(candidate.discovery_id, None, False)["deviceId"])
        service._connected_device = device_id
        try:
            await service._poll(device_id)
            assert service.device(device_id)["observedState"] == (
                "polling" if polling else "backoff"
            )
            assert sleeps == (2 if polling else 1)
            probes = service.probes(device_id)
            assert [p["fresh"] for p in probes] == [polling and n == 4 for n in range(1, 5)]
            temperatures = [
                event for event in bus.recent() if event.type == EventType.PROBE_TEMPERATURE
            ]
            heartbeats = [
                event for event in bus.recent() if event.type == EventType.THERMOMETER_HEARTBEAT
            ]
            if healthy_probe == 4:
                assert temperatures[0].observed_at == start + timedelta(seconds=20)
                assert temperatures[0].observed_at.isoformat() == probes[3]["observedAt"]
                assert temperatures[0].data["temperatureC"] == probes[3]["temperatureC"] == 20.0
                assert heartbeats[-1].observed_at == temperatures[0].observed_at
            else:
                assert temperatures == []
                if healthy_probe == 1:
                    assert probes[0]["observedAt"] == start.isoformat()
                    assert probes[0]["errorCode"] == "stale"
                    assert heartbeats[-1].data["lastSuccessfulCommunicationAt"] == start.isoformat()
                    assert heartbeats[-1].data["status"] == "stale"
                else:
                    assert not any(event.data["status"] == "healthy" for event in heartbeats)
                assert all(p["temperatureC"] is None for p in probes)
            battery = service.battery(device_id)
            assert battery is not None
            assert battery["available"] == battery_responds
            assert (
                battery["observedAt"]
                == (start + timedelta(seconds=0 if battery_responds else 5)).isoformat()
            )
        finally:
            await service.close()
            store.close()

    run(exercise())


def test_failed_battery_reads_obey_cadence_and_reconnect_resets_attempt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class RecoveringBatteryClient(Client):
        battery_payload = b""
        battery_reads = 0

        async def read_gatt_char(self, uuid: str) -> bytes:
            if uuid == BATTERY_LEVEL_UUID:
                self.battery_reads += 1
                return self.battery_payload
            return await super().read_gatt_char(uuid)

    subject = adapter()
    clients: list[RecoveringBatteryClient] = []

    def create_client(native: object, **kwargs: object) -> RecoveringBatteryClient:
        client = RecoveringBatteryClient(native, **kwargs)
        clients.append(client)
        return client

    subject._client_factory = create_client
    ticks = 100.0
    start = utc_now()
    monkeypatch.setattr(
        "pitblu_core.adapters.igrill_v202.utc_now",
        lambda: start + timedelta(seconds=ticks),
    )
    subject._clock = lambda: ticks
    candidate = run(subject.discover(1))[0]
    run(subject.connect(candidate))
    first = run(subject.read_snapshot())
    assert not first.battery_available and first.battery_percent is None
    assert first.battery_observed_at is not None
    ticks = 399
    cached_failure = run(subject.read_snapshot())
    assert cached_failure.battery_observed_at == first.battery_observed_at
    assert clients[0].battery_reads == 1
    ticks = 400
    second_failure = run(subject.read_snapshot())
    assert not second_failure.battery_available
    assert second_failure.battery_observed_at is not None
    assert second_failure.battery_observed_at > first.battery_observed_at
    assert clients[0].battery_reads == 2
    clients[0].battery_payload = bytes([59])
    ticks = 699
    assert not run(subject.read_snapshot()).battery_available
    assert clients[0].battery_reads == 2
    ticks = 700
    success = run(subject.read_snapshot())
    assert success.battery_available and success.battery_percent == 59
    assert clients[0].battery_reads == 3
    assert success.battery_observed_monotonic == 700
    clients[0].battery_payload = bytes([101])
    ticks = 1000
    invalid = run(subject.read_snapshot())
    assert not invalid.battery_available and invalid.battery_percent is None
    assert invalid.battery_observed_at == success.battery_observed_at
    assert invalid.battery_observed_monotonic == 700
    assert clients[0].battery_reads == 4

    run(subject.disconnect())
    run(subject.connect(candidate))
    next_connection = run(subject.read_snapshot())
    assert not next_connection.battery_available
    assert clients[1].battery_reads == 1
    run(subject.disconnect())
