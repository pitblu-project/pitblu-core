"""Production Bleak adapter for the Weber iGrill V202."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from datetime import datetime
from time import monotonic
from typing import Any, TypeVar
from uuid import uuid4

from bleak import BleakClient, BleakScanner

from pitblu_core.adapters.base import (
    AdapterDisconnectedError,
    AdapterError,
    UnsupportedDeviceError,
)
from pitblu_core.bluez import release_registered_connection
from pitblu_core.models import (
    DeviceSnapshot,
    DiscoveredDevice,
    ProbeReading,
    TelemetrySource,
    utc_now,
)
from pitblu_core.protocol import (
    APP_CHALLENGE,
    APP_CHALLENGE_UUID,
    BATTERY_LEVEL_UUID,
    DEVICE_CHALLENGE_UUID,
    DEVICE_RESPONSE_UUID,
    PROBE_TEMPERATURE_UUIDS,
    V202_TEMPERATURE_SERVICE_UUID,
    TemperatureOutOfRangeError,
    decode_battery_percent,
    decode_probe_temperature_c,
)

_T = TypeVar("_T")


async def _bounded(awaitable: Awaitable[_T], timeout: float, operation: str) -> _T:
    try:
        return await asyncio.wait_for(awaitable, timeout)
    except TimeoutError as exc:
        raise AdapterError(f"{operation} timed out") from exc


class BleakIGrillV202Adapter:
    """Read-only V202 adapter with no public Bluetooth-address surface."""

    def __init__(
        self,
        *,
        name_prefix: str = "iGrill_V202-",
        connect_timeout: float = 20.0,
        initialise_timeout: float = 15.0,
        read_timeout: float = 5.0,
        disconnect_timeout: float = 5.0,
        battery_interval: float = 300.0,
        clock: Callable[[], float] = monotonic,
        scanner: Any = BleakScanner,
        client_factory: Callable[..., Any] = BleakClient,
    ) -> None:
        if (
            min(
                connect_timeout,
                initialise_timeout,
                read_timeout,
                disconnect_timeout,
                battery_interval,
            )
            <= 0
        ):
            raise ValueError("adapter timeouts must be positive")
        self._name_prefix = name_prefix
        self._connect_timeout = connect_timeout
        self._initialise_timeout = initialise_timeout
        self._read_timeout = read_timeout
        self._disconnect_timeout = disconnect_timeout
        self._scanner = scanner
        self._client_factory = client_factory
        self._native_by_id: dict[str, object] = {}
        self._discovery_ids: dict[str, tuple[str, float]] = {}
        self._client: Any | None = None
        self._client_device: DiscoveredDevice | None = None
        self._initialised = False
        self._sequence = 0
        self._battery_interval = battery_interval
        self._clock = clock
        self._battery_due = 0.0
        self._battery_percent: int | None = None
        self._battery_observed_at: datetime | None = None
        self._battery_tick: float | None = None

    @property
    def source(self) -> TelemetrySource:
        return TelemetrySource.PHYSICAL

    @property
    def is_connected(self) -> bool:
        return bool(self._client is not None and self._client.is_connected)

    async def discover(self, duration: float) -> tuple[DiscoveredDevice, ...]:
        if duration <= 0:
            raise ValueError("scan duration must be positive")
        results = await _bounded(
            self._scanner.discover(timeout=duration, return_adv=True),
            duration + 1.0,
            "BLE scan",
        )
        discovered: list[DiscoveredDevice] = []
        self._native_by_id.clear()
        now = self._clock()
        self._discovery_ids = {
            key: entry for key, entry in self._discovery_ids.items() if entry[1] > now
        }
        for key, (native, advertisement) in results.items():
            name = advertisement.local_name or native.name or ""
            services = {uuid.lower() for uuid in advertisement.service_uuids}
            if not name.startswith(self._name_prefix) and (
                V202_TEMPERATURE_SERVICE_UUID not in services
            ):
                continue
            previous = self._discovery_ids.get(key)
            discovery_id = previous[0] if previous is not None else uuid4().hex
            self._discovery_ids[key] = (discovery_id, now + 300.0)
            self._native_by_id[discovery_id] = native
            discovered.append(
                DiscoveredDevice(
                    discovery_id=discovery_id,
                    name=name or "Weber iGrill V202",
                    model="igrill-v202",
                    rssi=advertisement.rssi,
                    _native=native,
                    _identity=getattr(native, "address", None),
                )
            )
        while len(self._discovery_ids) > 256:
            oldest = min(self._discovery_ids, key=lambda key: self._discovery_ids[key][1])
            del self._discovery_ids[oldest]
        return tuple(discovered)

    async def recover_registered(self, identity: str) -> bool:
        return await release_registered_connection(identity)

    async def connect(self, device: DiscoveredDevice) -> datetime | None:
        if device.model != "igrill-v202":
            raise UnsupportedDeviceError("device is not a current supported discovery result")
        if self.is_connected:
            connected = self._client_device
            assert connected is not None
            if connected._identity is not None:
                same_device = (
                    device._identity is not None
                    and device._identity.casefold() == connected._identity.casefold()
                )
            else:
                same_device = device._native is not None and device._native is connected._native
            if not same_device:
                raise AdapterError("BLE connection belongs to another device")
            if not self._initialised:
                raise AdapterError("BLE connection is not initialised")
            return None
        native = self._native_by_id.get(device.discovery_id)
        if native is None:
            raise UnsupportedDeviceError("device is not a current supported discovery result")

        client = self._client_factory(
            native,
            timeout=self._connect_timeout,
            pair=True,
            disconnected_callback=self._on_disconnect,
        )
        # Own the client before the first await. Authentication can fail after the
        # physical link is established, and a failed release must remain retryable.
        self._client = client
        self._client_device = device
        self._initialised = False
        try:
            await _bounded(
                client.connect(),
                self._connect_timeout,
                "BLE connection and GATT service resolution",
            )
            services = {service.uuid.lower() for service in client.services}
            if V202_TEMPERATURE_SERVICE_UUID not in services:
                raise UnsupportedDeviceError("device does not expose the V202 service")
            await self._authenticate(client)
            if self._client is not client or not client.is_connected:
                raise AdapterDisconnectedError("V202 disconnected during initialisation")
        except BaseException:
            if self._client is client:
                with contextlib.suppress(Exception):
                    await self.disconnect()
            raise
        self._initialised = True
        self._battery_due = self._clock()
        self._battery_percent = None
        self._battery_observed_at = None
        self._battery_tick = None
        return utc_now()

    async def disconnect(self) -> None:
        client = self._client
        if client is None:
            return
        failure = "BLE connection could not be released"
        if client.is_connected:
            try:
                await asyncio.wait_for(client.disconnect(), timeout=self._disconnect_timeout)
            except TimeoutError:
                failure = "BLE disconnect timed out"
            except Exception:
                # The release may have completed before the transport returned an error.
                pass
        if self._client is client and self.is_connected:
            device = self._client_device
            assert device is not None
            released = False
            if device._identity is not None:
                with contextlib.suppress(Exception):
                    released = await release_registered_connection(
                        device._identity, confirm_disconnected=True
                    )
            if not released and self._client is client and self.is_connected:
                raise AdapterError(failure)
        self._on_disconnect(client)

    async def read_snapshot(self) -> DeviceSnapshot:
        client = self._client
        if client is None or not client.is_connected or not self._initialised:
            raise AdapterDisconnectedError("V202 is not connected")

        self._sequence += 1
        successful_communication_at: datetime | None = None
        successful_communication_monotonic: float | None = None
        if self._clock() >= self._battery_due:
            try:
                battery_payload = bytes(
                    await _bounded(
                        client.read_gatt_char(BATTERY_LEVEL_UUID),
                        self._read_timeout,
                        "battery read",
                    )
                )
                self._battery_percent = decode_battery_percent(battery_payload)
            except Exception:
                self._battery_percent = None
            # Before the first success, report the attempt time for unavailable data.
            if self._battery_percent is not None or self._battery_tick is None:
                self._battery_observed_at = utc_now()
            if self._battery_percent is not None:
                successful_communication_at = self._battery_observed_at
                self._battery_tick = self._clock()
                successful_communication_monotonic = self._battery_tick
            self._battery_due = self._clock() + self._battery_interval

        probes: list[ProbeReading] = []
        for number, characteristic in enumerate(PROBE_TEMPERATURE_UUIDS, start=1):
            try:
                payload = bytes(
                    await _bounded(
                        client.read_gatt_char(characteristic),
                        self._read_timeout,
                        f"probe {number} read",
                    )
                )
                temperature = decode_probe_temperature_c(payload)
            except Exception as exc:
                probes.append(
                    ProbeReading(
                        number=number,
                        available=False,
                        present=False,
                        temperature_c=None,
                        observed_at=utc_now(),
                        observed_monotonic=self._clock(),
                        sequence=self._sequence,
                        source=self.source,
                        error_code=(
                            "temperature_out_of_range"
                            if isinstance(exc, TemperatureOutOfRangeError)
                            else type(exc).__name__
                        ),
                    )
                )
            else:
                successful_communication_at = utc_now()
                successful_communication_monotonic = self._clock()
                probes.append(
                    ProbeReading(
                        number=number,
                        available=True,
                        present=temperature is not None,
                        temperature_c=temperature,
                        observed_at=successful_communication_at,
                        observed_monotonic=successful_communication_monotonic,
                        sequence=self._sequence,
                        source=self.source,
                    )
                )

        return DeviceSnapshot(
            model="igrill-v202",
            probes=tuple(probes),
            battery_percent=self._battery_percent,
            battery_available=self._battery_percent is not None,
            battery_observed_at=self._battery_observed_at,
            battery_observed_monotonic=self._battery_tick,
            observed_at=utc_now(),
            sequence=self._sequence,
            source=self.source,
            successful_communication_at=successful_communication_at,
            observed_monotonic=self._clock(),
            successful_communication_monotonic=successful_communication_monotonic,
        )

    async def _authenticate(self, client: Any) -> None:
        await _bounded(
            client.write_gatt_char(APP_CHALLENGE_UUID, APP_CHALLENGE, response=True),
            self._initialise_timeout,
            "application challenge write",
        )
        challenge = bytes(
            await _bounded(
                client.read_gatt_char(DEVICE_CHALLENGE_UUID),
                self._initialise_timeout,
                "device challenge read",
            )
        )
        if len(challenge) != 16:
            raise AdapterError("device challenge has an invalid length")
        await _bounded(
            client.write_gatt_char(DEVICE_RESPONSE_UUID, challenge, response=True),
            self._initialise_timeout,
            "device response write",
        )

    def _on_disconnect(self, client: Any) -> None:
        if self._client is client:
            self._client = None
            self._client_device = None
            self._initialised = False
