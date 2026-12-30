"""Local browser admission and read-only network diagnostics."""

import asyncio
import contextlib
import json
import re
import sys
from ipaddress import ip_address
from pathlib import Path

from fastapi import Request, Response

from pitblu_core.diagnostics import _read

ASSETS = {
    "/pitblu-logo.png": "pitblu-logo.png",
    "/pitblu-header-logo.png": "pitblu-header-logo.png",
    "/": "index.html",
    "/console.js": "console.js",
    "/console.css": "console.css",
}
SWITCHES = ("mqtt.enabled", "server.api_enabled", "simulation.enabled")
EDITABLE = ("bluetooth.scan_duration", "polling.probe_interval", "polling.battery_interval")


def admitted(request: Request, port: int, *, https_host: str | None = None) -> bool:
    headers = request.headers
    peer = request.client
    host = headers.get("host", "")
    suffix = "" if port == 80 else f":{port}"
    base = f"https://{https_host}" if https_host else f"http://{host}"
    local = (
        peer
        and peer.host in {"127.0.0.1", "::1"}
        and host in {f"127.0.0.1{suffix}", f"[::1]{suffix}"}
    )
    if (
        not (host == https_host if https_host else local)
        or headers.getlist("host") != [host]
        or request.scope["query_string"]
        or headers.getlist("referer") not in ([], [base + "/"])
        or any(key == "forwarded" or key.startswith("x-forwarded-") for key in headers)
    ):
        return False
    origin = [base]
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
    if https_host and path in {"/admin/login", "/admin/logout", "/admin/control"}:
        return request.method == "POST"
    if https_host and path.endswith("/reconnect"):
        return False
    if request.method == "PATCH":
        return path == "/admin/settings"
    return request.method == "POST" and bool(
        re.fullmatch(r"/api/v1/(scans|devices(?:/[\w-]+/(connect|disconnect|reconnect))?)", path)
    )


def asset(path: str, mode: str) -> Response:
    name = ASSETS[path]
    file = Path(__file__).parent / "web" / name
    if name.endswith(".png"):
        return Response(file.read_bytes(), media_type="image/png")
    content = file.read_text(encoding="utf-8")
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


async def ssid(interface: str) -> str:
    for command in (("iwgetid", interface, "--raw"), ("iw", "dev", interface, "link")):
        with contextlib.suppress(OSError, TimeoutError):
            text = await _read(*command)
            if command[0] == "iw":
                text = next(
                    (
                        line.strip()[6:]
                        for line in text.splitlines()
                        if line.strip().startswith("SSID: ")
                    ),
                    "",
                )
            if text.strip():
                return text.strip()
    return ""


async def family_route(family: str) -> dict[str, str]:
    result = {"family": "IPv" + family}
    try:
        routes = json.loads(
            await _read("ip", "-j", "-" + family, "route", "show", "table", "main", "default")
        )
        if not routes:
            return result | {"link": "No default route"}
        candidates = [
            r for r in routes if r.get("dst") == "default" and "linkdown" not in r.get("flags", [])
        ]
        if not candidates:
            return result | {"link": "Disconnected"}
        metric = min(r.get("metric", 0) for r in candidates)
        best = [r for r in candidates if r.get("metric", 0) == metric]
        if len(best) != 1 or "nexthops" in best[0]:
            return result | {"link": "Multiple routes"}
        route = best[0]
        interface = route["dev"]
        if interface in {".", ".."} or not re.fullmatch(r"[\w.][\w.-]{0,14}", interface):
            return result
        result["interface"] = interface
        gateway = route.get("gateway")
        if gateway and ip_address(gateway).version == int(family):
            result["gateway"] = str(ip_address(gateway))
        info = json.loads(await _read("ip", "-j", "address", "show", "dev", interface))[0]
        state = info.get("operstate")
        result["link"] = {"UP": "Connected", "DOWN": "Disconnected"}.get(state, "Unknown")
        result["address"] = ", ".join(
            str(ip_address(a["local"]))
            for a in info["addr_info"]
            if a.get("family") == ("inet" if family == "4" else "inet6")
            and not a.get("tentative")
            and not a.get("dadfailed")
        )
        directory = Path("/sys/class/net", interface)
        if (directory / "wireless").exists() or (directory / "phy80211").exists():
            result["medium"] = "Wi-Fi"
            if state == "UP":
                with contextlib.suppress(OSError, TimeoutError):
                    result["ssid"] = await ssid(interface)
        elif (directory / "device").exists() and (directory / "type").read_text().strip() == "1":
            result["medium"] = "Ethernet"
        if "gateway" in result and state == "UP":
            await _read(
                "ping", "-" + family, "-I", interface, "-n", "-c", "1", "-W", "1", result["gateway"]
            )
            result["reachability"] = "Echo received"
    except (OSError, TimeoutError, KeyError, IndexError, ValueError, TypeError, AttributeError):
        pass
    return result


async def network() -> list[dict[str, str]]:
    if sys.platform != "linux":
        return []
    routes = list(await asyncio.gather(family_route("4"), family_route("6")))
    try:
        for row in json.loads(await _read("ip", "-j", "-4", "address", "show")):
            dev = row["ifname"]
            if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,14}", dev) or dev == routes[0].get(
                "interface"
            ):
                continue
            directory = Path("/sys/class/net", dev)
            wifi = (directory / "wireless").exists() or (directory / "phy80211").exists()
            if not wifi and (routes[0].get("interface") or not (directory / "device").exists()):
                continue
            connected = row.get("operstate") == "UP"
            item = {
                "family": "IPv4",
                "interface": dev,
                "medium": "Wi-Fi" if wifi else "Network",
                "link": {"UP": "Connected", "DOWN": "Disconnected"}.get(
                    row.get("operstate"), "Unknown"
                ),
                "address": ", ".join(
                    str(ip_address(a["local"]))
                    for a in row.get("addr_info", [])
                    if a.get("family") == "inet"
                    and not a.get("tentative")
                    and not a.get("dadfailed")
                ),
            }
            if wifi and connected:
                item["ssid"] = await ssid(dev)
            routes.append(item)
    except (OSError, TimeoutError, ValueError, TypeError, KeyError, AttributeError):
        pass
    return routes
