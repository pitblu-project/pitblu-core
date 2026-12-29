"""Local browser admission and read-only network diagnostics."""

import contextlib
import json
import re
import sys
from ipaddress import IPv4Address
from pathlib import Path

from fastapi import Request, Response

from pitblu_core.diagnostics import _read

ASSETS = {"/": "index.html", "/console.js": "console.js", "/console.css": "console.css"}
EDITABLE = ("bluetooth.scan_duration", "polling.probe_interval", "polling.battery_interval")


def admitted(request: Request, port: int) -> bool:
    headers = request.headers
    peer = request.client
    host = headers.get("host", "")
    suffix = "" if port == 80 else f":{port}"
    if (
        not peer
        or peer.host not in {"127.0.0.1", "::1"}
        or headers.getlist("host") != [host]
        or host not in {f"127.0.0.1{suffix}", f"[::1]{suffix}"}
        or request.scope["query_string"]
        or headers.getlist("referer") not in ([], [f"http://{host}/"])
        or any(key in headers for key in ("forwarded", "x-forwarded-for", "x-forwarded-host"))
    ):
        return False
    origin = [f"http://{host}"]
    if headers.getlist("origin") not in ([], origin):
        return False
    site = headers.getlist("sec-fetch-site")
    path: str = request.scope["path"]
    if path in ASSETS:
        return request.method == "GET" and site in ([], ["none"], ["same-origin"])
    if site != ["same-origin"] or headers.getlist("x-pitblu-console") != ["1"]:
        return False
    if request.method == "GET":
        return path in {"/admin/state", "/admin/settings", "/api/v1/events/stream"} or bool(
            re.fullmatch(r"/api/v1/(scans|operations)/[\w-]+", path)
        )
    if headers.getlist("origin") != origin:
        return False
    if request.method == "PATCH":
        return path == "/admin/settings"
    return request.method == "POST" and bool(
        re.fullmatch(r"/api/v1/(scans|devices(?:/[\w-]+/(connect|disconnect|reconnect))?)", path)
    )


def asset(path: str, mode: str) -> Response:
    name = ASSETS[path]
    content = (Path(__file__).parent / "web" / name).read_text(encoding="utf-8")
    return Response(
        content.replace("__MODE__", mode),
        media_type={"html": "text/html", "css": "text/css", "js": "text/javascript"}[
            name.split(".")[1]
        ],
        headers={
            "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; "
            "object-src 'none'; base-uri 'none'; form-action 'none'",
            "Referrer-Policy": "same-origin",
            "Cross-Origin-Resource-Policy": "same-origin",
            "Cross-Origin-Opener-Policy": "same-origin",
        },
    )


async def network() -> dict[str, str]:
    """Route lookup sends no traffic. A missing echo reply is inconclusive."""
    result: dict[str, str] = {}
    if sys.platform != "linux":
        return result
    try:
        route = json.loads(await _read("ip", "-j", "route", "get", "192.0.2.1"))[0]
        interface = route["dev"]
        if (
            interface in {".", ".."}
            or not re.fullmatch(r"[\w.-]{1,15}", interface)
            or interface.startswith("-")
        ):
            return result
        result.update(interface=interface, address=str(IPv4Address(route["prefsrc"])))
        if Path("/sys/class/net", interface, "wireless").exists():
            result["medium"] = "Wi-Fi"
            with contextlib.suppress(OSError, TimeoutError):
                result["ssid"] = (await _read("iwgetid", interface, "--raw")).strip()

        elif (
            Path("/sys/class/net", interface, "device").exists()
            and Path("/sys/class/net", interface, "type").read_text().strip() == "1"
        ):
            result["medium"] = "Ethernet"
        gateway = str(IPv4Address(route["gateway"]))
        result["gateway"] = gateway
        await _read("ping", "-n", "-c", "1", "-W", "1", gateway)
        result["reachability"] = "Echo received"
    except (OSError, TimeoutError, KeyError, IndexError, ValueError, TypeError):
        pass
    return result
