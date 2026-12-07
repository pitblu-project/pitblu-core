import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from pitblu_core.adapters.simulated import SimulatedIGrillAdapter
from pitblu_core.events import EventBus, EventType, TelemetryEvent
from pitblu_core.models import TelemetrySource, utc_now
from pitblu_core.mqtt import MqttPublisher, MqttSettings, mqtt_payload, retained, topic_for
from pitblu_core.service import AdministrationService
from pitblu_core.storage import AdministrativeStore
from pitblu_core.telemetry import TelemetryState

NOW = datetime(2026, 9, 5, 12, 0, tzinfo=UTC)


def event(event_type: EventType, *, probe: int | None = None) -> TelemetryEvent:
    data: dict[str, object] = {"temperatureC": 21.5} if probe else {"available": True}
    return TelemetryEvent(
        type=event_type,
        observed_at=NOW,
        sequence=9,
        source=TelemetrySource.SIMULATED,
        device_id=None if event_type is EventType.SERVICE_AVAILABILITY else "device-1",
        probe=probe,
        data=data,
    )


def test_topic_payload_and_retain_contract() -> None:
    assert topic_for("/custom/", event(EventType.SERVICE_AVAILABILITY)) == (
        "custom/v1/service/availability"
    )
    assert topic_for("pitblu", event(EventType.DEVICE_AVAILABILITY)).endswith(
        "/device-1/availability"
    )
    assert topic_for("pitblu", event(EventType.DEVICE_CONNECTION)).endswith("/device-1/connection")
    assert topic_for("pitblu", event(EventType.BATTERY)).endswith("/device-1/battery")
    heartbeat = event(EventType.THERMOMETER_HEARTBEAT)
    assert topic_for("pitblu", heartbeat).endswith("/device-1/heartbeat")
    assert retained(heartbeat.type)
    availability = event(EventType.PROBE_AVAILABILITY, probe=2)
    temperature = event(EventType.PROBE_TEMPERATURE, probe=2)
    assert topic_for("pitblu", availability).endswith("/probes/2/availability")
    assert topic_for("pitblu", temperature).endswith("/probes/2/temperature")
    payload = json.loads(mqtt_payload(temperature))
    assert payload == {
        "schemaVersion": 1,
        "observedAt": "2026-09-05T12:00:00+00:00",
        "sequence": 9,
        "source": "simulated",
        "deviceId": "device-1",
        "probe": 2,
        "temperatureC": 21.5,
    }
    assert retained(availability.type)
    assert not retained(EventType.PROBE_TEMPERATURE)


def test_topic_validation() -> None:
    missing_device = event(EventType.SERVICE_AVAILABILITY).model_copy(
        update={"type": EventType.BATTERY}
    )
    with pytest.raises(ValueError, match="device identifier"):
        topic_for("pitblu", missing_device)
    with pytest.raises(ValueError, match="probe number"):
        topic_for("pitblu", event(EventType.PROBE_TEMPERATURE))


class FakeClient:
    def __init__(self, entered: asyncio.Event, **options: Any) -> None:
        self.entered = entered
        self.options = options
        self.publications: list[tuple[str, str, int, bool]] = []

    async def __aenter__(self) -> "FakeClient":
        self.entered.set()
        return self

    async def __aexit__(self, *_args: object) -> None:
        return None

    async def publish(self, topic: str, payload: str, *, qos: int, retain: bool) -> None:
        self.publications.append((topic, payload, qos, retain))


def test_publisher_sets_last_will_and_publishes_online_event_and_offline() -> None:
    async def exercise() -> None:
        entered = asyncio.Event()
        clients: list[FakeClient] = []

        def factory(host: str, port: int, **options: Any) -> FakeClient:
            assert (host, port) == ("broker", 1883)
            result = FakeClient(entered, **options)
            clients.append(result)
            return result

        settings = MqttSettings(host="broker", base_topic="cook", source=TelemetrySource.SIMULATED)
        publisher = MqttPublisher(settings, client_factory=factory)
        bus = EventBus()
        task = asyncio.create_task(publisher.run(bus))
        await entered.wait()
        await asyncio.sleep(0)
        await bus.publish(event(EventType.PROBE_TEMPERATURE, probe=1))
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            async with asyncio.timeout(2):
                await task

        client = clients[0]
        will = client.options["will"]
        assert will.topic == "cook/v1/service/availability"
        assert will.qos == 1 and will.retain is True
        assert json.loads(will.payload)["source"] == "simulated"
        assert [publication[0] for publication in client.publications] == [
            "cook/v1/service/availability",
            "cook/v1/devices/device-1/probes/1/temperature",
            "cook/v1/service/availability",
        ]
        assert json.loads(client.publications[0][1])["available"] is True
        assert client.publications[1][2:] == (1, False)
        assert json.loads(client.publications[-1][1])["available"] is False

    asyncio.run(exercise())


@pytest.mark.parametrize("delete", [False, True], ids=["disconnect", "delete"])
def test_mqtt_overflow_reconciles_retained_state_without_reconnecting(delete: bool) -> None:
    async def exercise() -> None:
        ready, blocked, resume, reconciled, drained = (asyncio.Event() for _ in range(5))
        broker_state: dict[str, dict[str, Any]] = {}
        temperatures: list[float] = []
        connections = 0

        class SlowClient(FakeClient):
            async def publish(self, topic: str, payload: str, *, qos: int, retain: bool) -> None:
                value = json.loads(payload)
                if topic.endswith("/temperature") and not blocked.is_set():
                    blocked.set()
                    await resume.wait()
                await super().publish(topic, payload, qos=qos, retain=retain)
                if retain:
                    previous = broker_state.get(topic)
                    if previous is not None:
                        assert previous["sequence"] <= value["sequence"]
                    broker_state[topic] = value
                if topic.endswith("/device-1/probes/1/availability"):
                    (ready if value["available"] else reconciled).set()
                if topic.endswith("/temperature"):
                    temperatures.append(value["temperatureC"])
                if value.get("temperatureC") == 27.0:
                    drained.set()

        def factory(*_args: Any, **options: Any) -> SlowClient:
            nonlocal connections
            connections += 1
            return SlowClient(asyncio.Event(), **options)

        events = EventBus()
        telemetry = TelemetryState(events)
        adapter = SimulatedIGrillAdapter(probe_count=1, clock=utc_now)
        await adapter.connect((await adapter.discover(1))[0])
        snapshot = await adapter.read_snapshot()
        await telemetry.record("device-1", snapshot)
        publisher = MqttPublisher(MqttSettings(), client_factory=factory)
        task = asyncio.create_task(publisher.run(events))
        temperature = event(EventType.PROBE_TEMPERATURE, probe=1)
        try:
            async with asyncio.timeout(2):
                await ready.wait()
                await events.publish(temperature)
                await blocked.wait()
                if delete:
                    await telemetry.remove("device-1")
                    assert telemetry.probes("device-1") == []
                    assert telemetry.battery("device-1") is None
                else:
                    await telemetry.connection("device-1", "disconnected")
                    await telemetry.heartbeat_disconnected("device-1")
                noise = temperature.model_copy(update={"device_id": "unrelated-device"})
                for _ in range(110):
                    await events.publish(noise)

                # Both states enter the lagged batch. Replaying it after the
                # retained snapshot would put older sequences back on the broker.
                await telemetry.record("other-device", await adapter.read_snapshot())
                await telemetry.connection("other-device", "disconnected")
                resume.set()
                await reconciled.wait()
                await events.publish(noise.model_copy(update={"data": {"temperatureC": 27.0}}))
                await drained.wait()

            assert connections == 1
            assert publisher.state == "connected"
            assert temperatures == [21.5, 27.0]
            for event_type, probe, expected in (
                (EventType.DEVICE_AVAILABILITY, None, {"available": False}),
                (EventType.DEVICE_CONNECTION, None, {"state": "disconnected"}),
                (EventType.BATTERY, None, {"available": False, "percentage": None}),
                (EventType.PROBE_AVAILABILITY, 1, {"available": False, "present": True}),
                (EventType.THERMOMETER_HEARTBEAT, None, {"status": "disconnected"}),
            ):
                topic = topic_for("pitblu", event(event_type, probe=probe))
                assert {key: broker_state[topic][key] for key in expected} == expected
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            await telemetry.close()

    asyncio.run(exercise())


def test_mqtt_initial_retained_replay_precedes_updates_queued_during_online_write() -> None:
    async def exercise() -> None:
        blocked, resume, drained = (asyncio.Event() for _ in range(3))
        delivered: list[int] = []

        class SlowClient(FakeClient):
            async def publish(self, topic: str, payload: str, *, qos: int, retain: bool) -> None:
                value = json.loads(payload)
                if topic.endswith("/service/availability") and value["available"]:
                    blocked.set()
                    await resume.wait()
                if topic.endswith("/battery"):
                    delivered.append(value["sequence"])
                    if value["sequence"] == 3:
                        drained.set()

        events = EventBus()
        battery = event(EventType.BATTERY)
        await events.publish(battery.model_copy(update={"sequence": 1}))
        publisher = MqttPublisher(
            MqttSettings(), client_factory=lambda *_args, **kw: SlowClient(asyncio.Event(), **kw)
        )
        task = asyncio.create_task(publisher.run(events))
        try:
            async with asyncio.timeout(2):
                await blocked.wait()
                await events.publish(battery.model_copy(update={"sequence": 2}))
                await events.publish(battery.model_copy(update={"sequence": 3}))
                resume.set()
                await drained.wait()
            assert delivered == [1, 2, 3]
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    asyncio.run(exercise())


def test_mqtt_deduplicator_accepts_new_events_after_same_session_reregistration() -> None:
    async def exercise() -> None:
        events = EventBus()
        telemetry = TelemetryState(events)
        store = AdministrativeStore()
        tick = utc_now()

        def clock() -> datetime:
            nonlocal tick
            tick += timedelta(milliseconds=1)
            return tick

        adapter = SimulatedIGrillAdapter(probe_count=1, clock=clock)
        service = AdministrationService(adapter, store, telemetry)
        broker = FakeClient(asyncio.Event())
        publisher = MqttPublisher(MqttSettings())
        accepted: dict[tuple[str, str], dict[str, Any]] = {}

        async def deliver_recent() -> None:
            broker.publications.clear()
            for recent in events.recent():
                await publisher.publish_event(broker, recent)
            for topic, payload, _, is_retained in broker.publications:
                if not is_retained:
                    continue
                data = json.loads(payload)
                key = (data["sessionId"], topic)
                if data["sequence"] > accepted.get(key, {}).get("sequence", 0):
                    accepted[key] = data

        try:
            async with events.subscribe() as queue:

                async def wait_for_operation(operation: dict[str, object]) -> None:
                    async with asyncio.timeout(2):
                        while True:
                            update = await queue.get()
                            queue.task_done()
                            if update.data.get("operationId") == operation["operationId"]:
                                assert update.data["status"] == "succeeded"
                                return

                scan = service.start_scan(1)
                await wait_for_operation(scan)
                results = service.scan_result(str(scan["operationId"]))["devices"]
                assert isinstance(results, list)
                discovery_id = str(results[0]["discoveryId"])
                device_id = str(service.register(discovery_id, None, False)["deviceId"])
                await wait_for_operation(service.start_connection_operation(device_id, "connect"))
                await service.delete_device(device_id)
                await deliver_recent()
                topic = f"pitblu/v1/devices/{device_id}"
                session = events.session_id
                assert accepted[(session, f"{topic}/heartbeat")]["status"] == "disconnected"
                assert accepted[(session, f"{topic}/connection")]["state"] == "disconnected"
                assert accepted[(session, f"{topic}/availability")]["available"] is False
                deleted_states = accepted.copy()

                registered = service.register(discovery_id, None, False)
                assert registered["deviceId"] == device_id
                heartbeat = registered["heartbeat"]
                assert isinstance(heartbeat, dict)
                assert heartbeat["lastSuccessfulCommunicationAt"] is None
                assert (
                    heartbeat["sequence"]
                    >= deleted_states[(session, f"{topic}/heartbeat")]["sequence"]
                )
                await wait_for_operation(service.start_connection_operation(device_id, "connect"))
                await deliver_recent()

                for suffix, key, expected in (
                    ("heartbeat", "status", "healthy"),
                    ("connection", "state", "polling"),
                    ("availability", "available", True),
                    ("battery", "available", True),
                    ("probes/1/availability", "available", True),
                ):
                    stream = (session, f"{topic}/{suffix}")
                    assert accepted[stream][key] == expected
                    assert accepted[stream]["sequence"] > deleted_states[stream]["sequence"]
        finally:
            await service.close()
            store.close()

    asyncio.run(exercise())
