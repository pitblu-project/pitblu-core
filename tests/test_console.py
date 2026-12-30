import asyncio
import sys
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pitblu_core import console
from pitblu_core.adapters.simulated import SimulatedIGrillAdapter
from pitblu_core.api import create_app
from pitblu_core.auth import AdministratorTokens
from pitblu_core.configuration import ConfigurationManager
from pitblu_core.models import DiscoveredDevice, utc_now
from pitblu_core.storage import AdministrativeStore

URL = "http://127.0.0.1:8192"
BROWSER = {"Sec-Fetch-Site": "same-origin", "X-PitBlu-Console": "1", "Origin": URL}


@pytest.mark.parametrize("mode", ["none", "token"])
def test_browser(tmp_path: Path, mode: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def offline() -> dict[str, str]:
        return {}

    monkeypatch.setattr(console, "network", offline)
    with closing(AdministrativeStore()) as store:
        path = tmp_path / "config.yaml"
        path.write_text(f"auth: {{mode: {mode}}}\nserver: {{port: 8192}}")
        config = ConfigurationManager(
            store,
            yaml_path=path,
            environ={
                "PITBLU_SIMULATION__ENABLED": "true",
                "PITBLU_POLLING__BATTERY_INTERVAL": "20",
            },
        )
        token = AdministratorTokens(store).bootstrap() if mode == "token" else "not-a-real-token"
        app = create_app(store=store, configuration=config)
        with TestClient(app, base_url=URL, client=("127.0.0.1", 1234)) as api:
            page = api.get("/")
            assert page.status_code == 200 and token not in page.text
            assert f'data-mode="{mode}"' in page.text
            assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
            assert api.get("/console.css").status_code == 200
            script = api.get("/console.js").text
            assert "localStorage" not in script and "sessionStorage" not in script
            assert api.get("/?token=test").status_code == 403
            assert api.get("/admin/state").status_code == 403
            if mode == "token":
                assert api.get("/admin/state", headers=BROWSER).status_code == 401
                api.headers["Authorization"] = "Bearer " + token
            api.headers.update(BROWSER)
            for bad in [
                {"Origin": "null"},
                {"Origin": "http://127.0.0.1:8193"},
                {"Host": "localhost:8192"},
                {"Host": "127.0.0.1:65536"},
                {"Sec-Fetch-Site": "cross-site"},
                {"Referer": "https://example.org"},
                {"X-Forwarded-For": "127.0.0.1"},
                {"X-PitBlu-Console": "0"},
            ]:
                assert api.post("/api/v1/scans", headers=bad, json={}).status_code == 403
            assert api.post("/api/v1/auth/token/rotate").status_code == 403
            assert api.get("/api/v1/config").status_code == 403
            state = api.get("/admin/state").json()
            assert state["bluetooth"]["source"] == "simulated"
            assert state["server"] == {"bind": "127.0.0.1", "port": 8192}
            url = "/admin/settings"
            version = api.get(url).json()["version"]
            api.headers["If-Match"] = str(version)
            for key in ("server.port", "auth.mode", "polling.battery_interval", "mqtt.port"):
                assert api.patch(url, json={"values": {key: 10}}).status_code == 422
            key = "bluetooth.scan_duration"
            assert api.patch(url, json={"values": {key: 0}}).status_code == 422
            body = {"values": {key: 8}}
            del api.headers["Origin"]
            assert api.patch(url, json=body).status_code == 403
            api.headers["Origin"] = URL
            assert api.patch(url, json=body).status_code == 200
            assert api.patch(url, json=body).status_code == 409
            setting = api.get(url).json()["settings"][key]
            assert setting["value"] == 8 and setting["running"] == 5
        with TestClient(app, base_url=URL, client=("192.0.2.1", 1234)) as remote:
            assert remote.get("/").status_code == 403
            assert remote.get("/admin/state", headers=BROWSER).status_code == 403


def test_network(monkeypatch: pytest.MonkeyPatch) -> None:
    async def reader(*args: str) -> str:
        if "address" in args:
            return '[{"operstate":"UP","addr_info":[{"family":"inet","local":"192.0.2.2"}]}]'
        if "-6" in args:
            return "[]"
        if args[0] == "ip":
            assert "default" in args and "get" not in args
            return '[{"dst":"default","dev":"test0","prefsrc":"192.0.2.2","gateway":"192.0.2.1"}]'
        assert args[0] == "ping" and args[-1] == "192.0.2.1"
        return ""

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(console, "_read", reader)
    routes = asyncio.run(console.network())
    assert routes[1]["link"] == "No default route"
    assert routes[0]["reachability"] == "Echo received"


def test_connected_without_probes(tmp_path: Path) -> None:
    adapter = SimulatedIGrillAdapter(clock=utc_now)
    for number in range(1, 5):
        adapter.configure_probe(number, present=False)
    with closing(AdministrativeStore()) as store:
        path = tmp_path / "config.yaml"
        path.write_text("auth: {mode: none}\nserver: {port: 8192}")
        config = ConfigurationManager(store, yaml_path=path, environ={})
        app = create_app(store=store, configuration=config, adapter=adapter)
        with TestClient(app, base_url=URL, client=("127.0.0.1", 1234), headers=BROWSER) as api:
            scan = api.post("/api/v1/scans", json={}).json()
            for _ in range(50):
                result = api.get("/api/v1/scans/" + scan["operationId"]).json()
                if result["status"] == "succeeded":
                    break
            selected = result["devices"][0]["discoveryId"]
            created = api.post(
                "/api/v1/devices", json={"discoveryId": selected, "connect": True}
            ).json()
            for _ in range(50):
                state = api.get("/admin/state").json()
                snapshot = state["devices"][0]
                if snapshot["probes"]:
                    break
            assert snapshot["device"]["deviceId"] == created["device"]["deviceId"]
            assert state["bluetooth"]["connected"]
            assert snapshot["device"]["heartbeat"]["status"] == "healthy"
            assert len(snapshot["probes"]) == 4
            assert all(p["fresh"] and p["presence"] == "absent" for p in snapshot["probes"])
            assert snapshot["battery"]["percentage"] == 100


def test_same_name_different_identity(tmp_path: Path) -> None:
    with closing(AdministrativeStore()) as store:
        path = tmp_path / "config.yaml"
        path.write_text("auth: {mode: none}")
        config = ConfigurationManager(store, yaml_path=path, environ={})
        service = create_app(
            store=store, configuration=config, adapter=SimulatedIGrillAdapter()
        ).state.service
        devices = tuple(
            DiscoveredDevice(key, "Same", "igrill-v202", None, _identity=key)
            for key in ("first", "second")
        )
        service._remember_candidates(devices)

        async def register() -> None:
            ids = {service.register(d.discovery_id, None, True)["deviceId"] for d in devices}
            assert len(ids) == 2
            await asyncio.sleep(0)

        asyncio.run(register())


def test_ipv6_filtered_echo(monkeypatch: pytest.MonkeyPatch) -> None:
    async def reader(*args: str) -> str:
        if "address" in args:
            return '[{"operstate":"UP","addr_info":[{"family":"inet6","local":"2001:db8::1"}]}]'
        if "route" in args:
            return (
                '[{"dst":"default","dev":"test1","metric":20},'
                '{"dst":"default","dev":"test2","metric":5,"gateway":"fe80::1"}]'
            )
        assert args[:4] == ("ping", "-6", "-I", "test2")
        raise TimeoutError

    monkeypatch.setattr(console, "_read", reader)
    route = asyncio.run(console.family_route("6"))
    assert route["address"] == "2001:db8::1"
    assert route["gateway"] == "fe80::1"
    assert route["link"] == "Connected"
    assert "reachability" not in route


def test_network_interfaces(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(console, "Path", lambda base, device: tmp_path / device)
    for dev, detail in [("wired", "device"), ("wifi", "phy80211")]:
        (tmp_path / dev / detail).mkdir(parents=True)
    (tmp_path / "wired/type").write_text("1")

    async def read(*args: str) -> str:
        if args[0] == "iw":
            assert args == ("iw", "dev", "wifi", "link")
            return "    SSID: Test network"
        if args[0] in {"iwgetid", "ping"}:
            raise OSError
        if "route" in args:
            assert args[-3:] == ("table", "main", "default")
            if "-6" in args:
                return "[]"
            return (
                '[{"dev":"wrong","dst":"192.0.2.0/24"},'
                '{"dst":"default","dev":"wired","gateway":"192.0.2.1"}]'
            )
        if "wired" in args:
            return '[{"operstate":"UP","addr_info":[{"family":"inet","local":"192.0.2.2"}]}]'
        return '[{"ifname":"wifi","operstate":"UP"},{"ifname":"wired"},{"ifname":"../bad"}]'

    monkeypatch.setattr(console, "_read", read)
    primary, ipv6, wifi = asyncio.run(console.network())
    assert primary["interface"] == "wired" and primary["medium"] == "Ethernet"
    assert primary["gateway"] == "192.0.2.1" and primary["address"] == "192.0.2.2"
    assert "reachability" not in primary
    assert ipv6["link"] == "No default route"
    assert wifi["medium"] == "Wi-Fi" and wifi["ssid"] == "Test network"
