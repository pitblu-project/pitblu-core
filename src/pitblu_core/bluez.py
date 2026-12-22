"""Bounded recovery of a single registered device's leftover BlueZ connection."""

import asyncio
import os
import re
import sys

from pitblu_core.adapter_errors import AdapterError

_RELEASE_CONFIRM_TIMEOUT = 3.0
_RELEASE_CONFIRM_INTERVAL = 0.20


class RegisteredDeviceMissing(AdapterError):
    """BlueZ has no record of this identity (not a failed link release)."""


async def _command(action: str, identity: str) -> bytes:
    process = await asyncio.create_subprocess_exec(
        "bluetoothctl",
        "--timeout",
        "5",
        action,
        identity,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env={**os.environ, "LC_ALL": "C"},
    )
    try:
        output, _ = await asyncio.wait_for(process.communicate(), timeout=7)
        # Only recognise an explicit missing-record response from the info command.
        # Other failures (adapter offline, permission denied, timeout) remain errors.
        if action == "info" and any(
            line.strip()
            in {
                f"Device {identity} not available".encode(),
                f"Device {identity.upper()} not available".encode(),
            }
            for line in output.splitlines()
        ):
            raise RegisteredDeviceMissing("registered-device BlueZ record missing")
        if process.returncode != 0:
            raise AdapterError("registered-device BlueZ command failed")
        return output
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


def _reported_connected(info: bytes) -> bool | None:
    fields = [line.strip() for line in info.splitlines() if line.strip().startswith(b"Connected:")]
    if fields == [b"Connected: yes"]:
        return True
    if fields == [b"Connected: no"]:
        return False
    return None


async def release_registered_connection(
    identity: str, *, confirm_disconnected: bool = False
) -> bool:
    """Never unpair, scan by name, or reset an adapter; only release this identity."""
    if sys.platform != "linux" or not re.fullmatch(
        r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}", identity
    ):
        return False
    try:
        try:
            connected = _reported_connected(await _command("info", identity))
        except RegisteredDeviceMissing:
            # Rediscovery is safe, but absence cannot confirm release of a known live link.
            return False
        if connected is not True:
            return confirm_disconnected and connected is False
        await _command("disconnect", identity)
        try:
            async with asyncio.timeout(_RELEASE_CONFIRM_TIMEOUT):
                connected = _reported_connected(await _command("info", identity))
                while connected is True:
                    await asyncio.sleep(_RELEASE_CONFIRM_INTERVAL)
                    connected = _reported_connected(await _command("info", identity))
        except TimeoutError as exc:
            raise AdapterError("registered-device BlueZ connection could not be released") from exc
        if connected is not False:
            raise AdapterError("registered-device BlueZ connection could not be released")
        return True
    except (OSError, TimeoutError) as exc:
        raise AdapterError("registered-device BlueZ recovery unavailable") from exc
