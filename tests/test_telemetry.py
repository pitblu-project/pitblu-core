import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from pitblu_core.events import EventBus, EventType
from pitblu_core.models import DeviceSnapshot, ProbeReading, TelemetrySource
from pitblu_core.mqtt import mqtt_payload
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
