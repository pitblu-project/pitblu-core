"""Fixed local operations available only from the authenticated HTTPS console."""

import hashlib
import os
import platform
import re
import socket
import sys
from pathlib import Path

from pitblu_core.diagnostics import _read

MODEL = Path("/proc/device-tree/model")
BOOT = Path("/proc/sys/kernel/random/boot_id")
RFKILL = Path("/sys/class/rfkill")
POWER = ("/usr/bin/bluetoothctl", "--timeout", "3", "power", "on")
RESTART = (
    "/usr/bin/systemctl",
    "--no-ask-password",
    "--no-block",
    "restart",
    "pitblu-core.service",
)
REBOOT = (
    "/usr/bin/busctl",
    "--allow-interactive-authorization=no",
    "call",
    "org.freedesktop.login1",
    "/org/freedesktop/login1",
    "org.freedesktop.login1.Manager",
    "Reboot",
    "b",
    "false",
)


def hostname() -> str:
    try:
        return socket.gethostname()
    except OSError:
        return ""


def simulator_only() -> bool:
    return hostname().split(".")[0].lower() in {"", "pitblu-dev"}


def _file(path: Path) -> str:
    try:
        return path.read_text(encoding="utf8").strip("\0\r\n ")
    except (OSError, UnicodeError):
        return ""


def _tag(identifier: str) -> str:
    if not re.fullmatch("[0-9a-f]{32}", identifier.replace("-", "")):
        return ""
    return hashlib.sha256(identifier.encode()).hexdigest()[:24]


def identity() -> dict[str, str]:
    boot = _tag(_file(BOOT))
    invocation = _tag(os.environ.get("INVOCATION_ID", ""))
    model = _file(MODEL)
    try:
        system = (
            platform.freedesktop_os_release()["PRETTY_NAME"]
            if sys.platform == "linux"
            else platform.system()
        )
    except (KeyError, OSError):
        system = ""
    return {
        "hostname": hostname(),
        "model": model,
        "system": system,
        "boot": boot,
        "invocation": invocation,
    }


def managed(info: dict[str, str]) -> bool:
    return bool(
        sys.platform == "linux"
        and os.environ.get("PITBLU_MANAGED") == "true"
        and info["boot"]
        and info["invocation"]
    )


def radio_clear() -> bool:
    # Do not unblock hardware or software switches or guess between controllers.
    radios = [p for p in RFKILL.glob("rfkill*") if _file(p / "type") == "bluetooth"]
    return len(radios) == 1 and all(_file(radios[0] / flag) == "0" for flag in ("hard", "soft"))


async def powered() -> bool | None:
    try:
        output = await _read("/usr/bin/bluetoothctl", "--timeout", "2", "show")
    except (OSError, TimeoutError):
        return None
    for line in output.splitlines():
        if line.strip() in {"Powered: yes", "Powered: no"}:
            return line.strip() == "Powered: yes"
    return None


async def execute(action: str, simulated: bool) -> bool:
    info = identity()
    if not managed(info):
        return False
    if action == "restart":
        await _read(*RESTART)
    elif action == "reboot" and info["model"].startswith("Raspberry Pi "):
        await _read(*REBOOT)
    elif (
        action == "bluetooth"
        and not simulated
        and not simulator_only()
        and radio_clear()
        and await powered() is False
    ):
        await _read(*POWER)
        return await powered() is True
    else:
        return False
    return True
