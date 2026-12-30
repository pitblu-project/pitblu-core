import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from pitblu_core.api import create_app
from pitblu_core.auth import AdministratorTokens
from pitblu_core.configuration import ConfigurationManager
from pitblu_core.events import EventBus, EventType
from pitblu_core.models import DeviceSnapshot, ProbeReading, TelemetrySource
from pitblu_core.mqtt import mqtt_payload
from pitblu_core.storage import AdministrativeStore
from pitblu_core.telemetry import TelemetryState

NOW = datetime(2026, 9, 5, 12, 0, tzinfo=UTC)


def snapshot() -> DeviceSnapshot:
    probes = (
        ProbeReading(1, True, True, 20.0, NOW, 7, TelemetrySource.PHYSICAL),
        ProbeReading(2, True, False, None, NOW, 7, TelemetrySource.PHYSICAL),
    )
    return DeviceSnapshot("igrill-v202", probes, 60, True, NOW, 7, TelemetrySource.PHYSICAL)


def test_telemetry_record_views_events_stale_transition_and_removal() -> None:
    async def exercise() -> None:
        bus = EventBus(history_size=30)
        state = TelemetryState(bus, stale_after=15, clock=lambda: NOW)
        await state.record("device-1", snapshot())
        assert state.probes("device-1")[0]["temperatureC"] == 20.0
        assert state.probes("device-1")[0]["fresh"] is True
        assert state.battery("device-1")["percentage"] == 60  # type: ignore[index]
        initial_types = [item.type for item in bus.recent()]
        assert all(item.device_id == "device-1" for item in bus.recent())
        assert all(item.observed_at == NOW for item in bus.recent())
        assert initial_types == [
            EventType.DEVICE_AVAILABILITY,
            EventType.BATTERY,
            EventType.PROBE_AVAILABILITY,
            EventType.PROBE_TEMPERATURE,
            EventType.PROBE_AVAILABILITY,
        ]

        assert await state.mark_stale(NOW + timedelta(seconds=14)) == ()
        assert await state.mark_stale(NOW + timedelta(seconds=15)) == ("device-1",)
        assert await state.mark_stale(NOW + timedelta(seconds=30)) == ()
        availability = [item for item in bus.recent() if item.type is EventType.DEVICE_AVAILABILITY]
        assert [item.sequence for item in availability] == [7, 8]
        stale_probe = state.probes("device-1")[0]
        assert stale_probe["available"] is False
        assert stale_probe["temperatureC"] is None
        assert stale_probe["errorCode"] == "stale"
        assert state.battery("device-1")["fresh"] is False  # type: ignore[index]

        await state.connection("device-1", "disconnected")
        assert bus.recent()[-1].data == {"available": False, "reason": "disconnected"}
        await state.remove("device-1")
        assert state.probes("device-1") == []
        assert state.battery("device-1") is None
        await state.connection("device-1", "polling")
        await state.close()

    asyncio.run(exercise())


def test_stale_threshold_must_be_positive() -> None:
    try:
        TelemetryState(EventBus(), stale_after=0)
    except ValueError as exc:
        assert "positive" in str(exc)
    else:
        raise AssertionError("invalid stale threshold was accepted")


def test_cached_battery_is_not_republished_or_given_a_new_observation_time() -> None:
    async def exercise() -> None:
        bus = EventBus()
        state = TelemetryState(bus, clock=lambda: NOW)
        first = replace(snapshot(), battery_observed_at=NOW)
        await state.record("device", first)
        second = replace(first, sequence=8, observed_at=NOW + timedelta(seconds=5))
        await state.record("device", second)
        assert len([event for event in bus.recent() if event.type == EventType.BATTERY]) == 1
        assert state.battery("device")["observedAt"] == NOW.isoformat()  # type: ignore[index]
        await state.mark_stale(NOW + timedelta(seconds=30))
        assert state.battery("device")["percentage"] is None  # type: ignore[index]
        await state.close()

    asyncio.run(exercise())


def test_probe_expiry_invalidates_only_elapsed_channels() -> None:
    async def exercise() -> None:
        bus = EventBus()
        late = NOW + timedelta(seconds=10)
        now = late
        scheduled: asyncio.Queue[tuple[float, asyncio.Event]] = asyncio.Queue()

        async def controlled_sleep(delay: float) -> None:
            elapsed = asyncio.Event()
            scheduled.put_nowait((delay, elapsed))
            await elapsed.wait()

        state = TelemetryState(
            bus,
            clock=lambda: now,
            sleep=controlled_sleep,
            monotonic_clock=lambda: (now - NOW).total_seconds(),
        )
        first = snapshot()
        probes = (first.probes[0], replace(first.probes[1], observed_at=late))
        try:
            assert await state.record("device", replace(first, probes=probes, observed_at=late))
            delay, elapsed = await asyncio.wait_for(scheduled.get(), timeout=1)
            assert delay == 5
            now += timedelta(seconds=delay)
            elapsed.set()
            delay, elapsed = await asyncio.wait_for(scheduled.get(), timeout=1)
            assert delay == 10
            early_probe, late_probe = state.probes("device")
            assert early_probe["temperatureC"] is None
            assert early_probe["fresh"] is False
            assert late_probe["fresh"] is True
            events = {event.type: event for event in bus.retained_state() if event.probe is None}
            assert events[EventType.DEVICE_AVAILABILITY].data["available"] is True
            probe_state = next(event for event in bus.retained_state() if event.probe == 1)
            assert probe_state.type is EventType.PROBE_AVAILABILITY
            assert probe_state.data == {
                "available": False,
                "present": True,
                "presence": "unknown",
                "reason": "stale",
            }
            mqtt = json.loads(mqtt_payload(probe_state))
            assert mqtt["observedAt"] == early_probe["observedAt"]
            assert mqtt["available"] == early_probe["available"]

            now += timedelta(seconds=delay)
            elapsed.set()
            await asyncio.wait_for(state._stale_tasks["device"], timeout=1)
            assert all(not view["fresh"] for view in state.probes("device"))
            device_state = next(
                event
                for event in bus.retained_state()
                if event.type is EventType.DEVICE_AVAILABILITY
            )
            assert device_state.data == {"available": False, "reason": "stale"}
        finally:
            await state.close()

    asyncio.run(exercise())


def test_battery_deadline_uses_polling_and_read_settings() -> None:
    store = AdministrativeStore()
    AdministratorTokens(store).bootstrap()
    config = ConfigurationManager(
        store,
        environ={
            "PITBLU_POLLING__BATTERY_INTERVAL": "20",
            "PITBLU_POLLING__PROBE_INTERVAL": "2",
            "PITBLU_BLUETOOTH__READ_TIMEOUT": "1",
        },
    )
    app = create_app(store=store, configuration=config)
    assert app.state.service.telemetry.battery_stale_after == timedelta(seconds=31)
    store.close()


def test_battery_age_is_independent_of_probe_and_heartbeat_updates() -> None:
    async def exercise(limit: int, *, gap: bool = False) -> None:
        tick = 0
        bus = EventBus(history_size=500)
        state = TelemetryState(
            bus, clock=lambda: NOW, monotonic_clock=lambda: tick, battery_stale_after=limit
        )
        assert state.battery("d") is None

        async def record(measured: int, *, valid: bool = True) -> None:
            at = NOW + timedelta(seconds=tick)
            sample = snapshot()
            await state.record(
                "d",
                replace(
                    sample,
                    sequence=tick + 1,
                    observed_at=at,
                    observed_monotonic=tick,
                    successful_communication_at=at,
                    successful_communication_monotonic=tick,
                    probes=tuple(
                        replace(p, observed_at=at, observed_monotonic=tick) for p in sample.probes
                    ),
                    battery_percent=60 if valid else None,
                    battery_available=valid,
                    battery_observed_at=NOW + timedelta(seconds=measured),
                    battery_observed_monotonic=measured if valid else None,
                ),
            )

        for elapsed in range(0, limit, 5):
            tick = elapsed
            await record(0)
        tick = limit - 1
        await state.mark_stale()
        battery = state.battery("d")
        assert battery and battery["fresh"] and battery["observedAt"] == NOW.isoformat()
        assert len([e for e in bus.recent() if e.type == EventType.BATTERY]) == 1
        stream = bus.stream()
        pending = asyncio.ensure_future(anext(stream))
        await asyncio.sleep(0)  # Let the stream subscribe before expiry.
        tick = limit
        assert await state.mark_stale() == ("d",)
        event = bus.recent()[-1]
        assert event.type == EventType.BATTERY
        mqtt = json.loads(mqtt_payload(event))
        frame = await asyncio.wait_for(pending, timeout=1)
        assert "event: device.battery" in frame
        sse = json.loads(frame.split("data: ", 1)[1])
        assert sse["sessionId"] == mqtt["sessionId"] == bus.session_id
        assert sse["sequence"] == mqtt["sequence"] == event.sequence
        battery = state.battery("d")
        assert battery and battery["fresh"] is False
        assert battery["available"] is mqtt["available"] is sse["data"]["available"] is False
        assert battery["percentage"] is mqtt["percentage"] is sse["data"]["percentage"] is None
        assert battery["observedAt"] == mqtt["observedAt"] == NOW.isoformat()
        assert datetime.fromisoformat(sse["observedAt"]) == NOW
        await record(0)
        assert state.probes("d")[0]["fresh"]
        assert state.heartbeat("d", desired_state="connected")["fresh"]
        assert state.battery("d") == battery | {"sequence": tick + 1}
        for tick in (limit + 1, limit + 2):
            await record(tick)
            battery = state.battery("d")
            assert battery and battery["percentage"] == 60 and battery["fresh"]
            assert battery["observedAt"] == (NOW + timedelta(seconds=tick)).isoformat()
        assert len([e for e in bus.recent() if e.type == EventType.BATTERY]) == 4
        if gap:
            tick += 15
            await state.mark_stale()
            hidden = state.battery("d")
            assert hidden and not hidden["fresh"]
        await state.connection("d", "disconnected")
        tick += 1
        await record(limit + 2)
        stale = state.battery("d")
        assert stale and not stale["fresh"]
        assert len([e for e in bus.recent() if e.type == EventType.BATTERY]) == 5
        tick += 1
        await record(tick, valid=False)
        failed = state.battery("d")
        assert failed and not failed["available"] and failed["observedAt"] == battery["observedAt"]
        tick += 1
        await record(tick)
        recovered = state.battery("d")
        assert recovered and recovered["fresh"]
        await state.close()

    asyncio.run(exercise(350))
    asyncio.run(exercise(31))
    asyncio.run(exercise(350, gap=True))


def test_delayed_battery_and_failed_update_cannot_refresh_cached_value() -> None:
    async def exercise() -> None:
        state = TelemetryState(EventBus(), clock=lambda: NOW, monotonic_clock=lambda: 500)
        missing = replace(snapshot(), battery_percent=None, battery_available=False)
        await state.record("d", missing)
        battery = state.battery("d")
        assert battery and not battery["fresh"] and battery["percentage"] is None
        old = replace(snapshot(), sequence=8, battery_observed_at=NOW - timedelta(seconds=350))
        await state.record("d", old)
        battery = state.battery("d")
        assert battery and not battery["fresh"] and battery["percentage"] is None
        assert state.probes("d")[0]["fresh"]
        measured = replace(snapshot(), sequence=9, battery_observed_at=NOW - timedelta(seconds=1))
        await state.record("d", measured)
        battery = state.battery("d")
        assert battery and battery["percentage"] == 60
        await state.record("d", replace(missing, sequence=10, battery_observed_at=NOW))
        failed = state.battery("d")
        assert failed and not failed["fresh"] and failed["percentage"] is None
        assert failed["observedAt"] == battery["observedAt"]
        await state.record("d", replace(measured, sequence=11))
        assert state.battery("d") == failed | {"sequence": 11}
        await state.close()

    asyncio.run(exercise())


def test_snapshot_gap_restores_only_a_still_valid_battery() -> None:
    async def exercise() -> None:
        tick = 0
        bus = EventBus(history_size=100)
        state = TelemetryState(
            bus, clock=lambda: NOW + timedelta(seconds=tick), monotonic_clock=lambda: tick
        )
        sample = snapshot()

        async def cached() -> None:
            at = NOW + timedelta(seconds=tick)
            await state.record(
                "d",
                replace(
                    sample,
                    sequence=tick + 1,
                    observed_at=at,
                    observed_monotonic=tick,
                    battery_observed_at=NOW,
                    battery_observed_monotonic=0,
                    successful_communication_at=at,
                    successful_communication_monotonic=tick,
                    probes=tuple(
                        replace(p, observed_at=at, observed_monotonic=tick) for p in sample.probes
                    ),
                ),
            )

        await cached()
        tick = 15
        await state.mark_stale()
        stale = state.battery("d")
        assert stale and not stale["fresh"] and stale["percentage"] is None
        tick = 16
        await cached()
        restored = state.battery("d")
        assert restored and restored["fresh"] and restored["percentage"] == 60
        assert restored["observedAt"] == stale["observedAt"] == NOW.isoformat()
        assert state.heartbeat("d", desired_state="connected")["fresh"]
        assert state.probes("d")[0]["fresh"]
        tick = 17
        await cached()
        events = [e for e in bus.recent() if e.type == EventType.BATTERY]
        assert [e.sequence for e in events] == [1, 2, 17]
        assert [e.data["available"] for e in events] == [True, False, True]
        assert all(e.observed_at == NOW for e in events)
        mqtt = json.loads(mqtt_payload(events[-1]))
        sse = json.loads(events[-1].model_dump_json(by_alias=True))
        assert mqtt["percentage"] == sse["data"]["percentage"] == restored["percentage"]
        assert mqtt["available"] is sse["data"]["available"] is restored["available"] is True
        assert datetime.fromisoformat(sse["observedAt"]) == NOW
        assert mqtt["observedAt"] == restored["observedAt"]
        tick = 349
        await cached()
        before = state.battery("d")
        assert before and before["fresh"]
        tick = 350
        await cached()
        expired = state.battery("d")
        assert expired and not expired["fresh"]
        await state.close()

    asyncio.run(exercise())
