import asyncio
import io
import json
import os
import platform
import socket
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from ipaddress import IPv4Network
from pathlib import Path

import pytest
import uvicorn
from fastapi import FastAPI
from fastapi.testclient import TestClient

from pitblu_core import appliance, first_run, web_access
from pitblu_core.api import create_app
from pitblu_core.auth import AdministratorTokens
from pitblu_core.configuration import ConfigurationManager
from pitblu_core.security import RequestBounds
from pitblu_core.server import GracefulServer
from pitblu_core.storage import AdministrativeStore
from pitblu_core.terminal import Terminal

SECRET = "private test passphrase"
LOGIN = {"username": "operator", "password": SECRET}
URL = "https://10.1.2.3:8443"
BROWSER = {"Origin": URL, "Sec-Fetch-Site": "same-origin", "X-PitBlu-Console": "1"}


class Screen(io.StringIO):
    def isatty(self) -> bool:
        return True


@pytest.fixture
def account(monkeypatch: pytest.MonkeyPatch) -> first_run.Account:
    if sys.platform == "win32":
        monkeypatch.setattr(first_run, "OPENSSL", "C:/Program Files/Git/usr/bin/openssl.exe")
    return first_run.generate("10.1.2.3", 8443, "operator", SECRET)


def test_interactive(account: first_run.Account, monkeypatch: pytest.MonkeyPatch) -> None:
    screen = Screen()
    with pytest.raises(ValueError):
        first_run.configure(Terminal(output_stream=io.StringIO()), "", 8080)
    monkeypatch.setattr(sys, "stderr", screen)
    monkeypatch.setattr(first_run, "NETWORKS", (IPv4Network("127.0.0.0/8"),))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    answers = iter(["0.0.0.0", "", "", "8080", "", str(port), "bad name", "operator"])
    passwords = iter(["short", SECRET, "mismatch", SECRET, SECRET])
    terminal = Terminal(
        input_stream=screen,
        output_stream=screen,
        input_fn=lambda _: next(answers),
        secret_fn=lambda _: next(passwords),
    )
    new = first_run.configure(terminal, "127.0.0.1", 8080)
    assert new.salt != account.salt and new.verifier != account.verifier
    assert new.verify("operator", SECRET)
    assert not new.verify("other", SECRET)
    first_run.describe(new, terminal)
    assert f"https://127.0.0.1:{port}/" in screen.getvalue()
    for hidden in (SECRET, new.verifier, new.key):
        assert hidden not in screen.getvalue() + repr(new)


@pytest.mark.parametrize(
    "host", ["0.0.0.0", "::", "127.0.0.1", "8.8.8.8", "localhost", "169.254.1.2", ""]
)
def test_reject_non_lan(host: str) -> None:
    assert not first_run.private(host)
    with pytest.raises(ValueError):
        first_run.generate(host, 8443, "operator", SECRET)


@pytest.mark.parametrize("mode", ["token", "none"])
def test_browser_access(
    tmp_path: Path, account: first_run.Account, mode: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 1.0
    monkeypatch.setattr(web_access, "monotonic", lambda: now)
    with closing(AdministrativeStore()) as store:
        yaml = tmp_path / "config.yaml"
        yaml.write_text(f"auth: {{mode: {mode}}}")
        config = ConfigurationManager(
            store, yaml_path=yaml, environ={"PITBLU_SIMULATION__ENABLED": "true"}
        )
        token = AdministratorTokens(store).bootstrap()
        app = create_app(store=store, configuration=config)
        gateway = web_access.WebAccess(app, account)
        app.state.web_enabled = True
        wrapped = RequestBounds(gateway, maximum_bytes=8192)
        with TestClient(app, client=("10.1.2.4", 1234)) as api:
            assert api.get("/").status_code == 403
            client = TestClient(wrapped, base_url=URL, client=("10.1.2.4", 1234))
            page = client.get("/")
            assert 'data-mode="password"' in page.text
            assert token not in page.text and SECRET not in page.text
            client.headers.update(BROWSER)
            login = "/admin/login"
            for bad in (
                {"Origin": "null"},
                {"Host": "10.1.2.3:8080"},
                {"Sec-Fetch-Site": "cross-site"},
                {"X-Forwarded-For": "127.0.0.1"},
                {"X-PitBlu-Console": "0"},
                {"Authorization": "Bearer " + token},
            ):
                assert client.post(login, headers=bad, json=LOGIN).status_code == 403
            assert client.post(login + "?x=1", json=LOGIN).status_code == 403
            assert client.post(login, json={"password": "x" * 9000}).status_code == 413
            assert client.post(login, json={}).status_code == 401
            assert client.post(login, json={**LOGIN, "password": "wrong"}).status_code == 401
            assert client.get("/admin/state").status_code == 401
            assert client.post("/api/v1/scans", json={}).status_code == 401
            result = client.post(login, json=LOGIN)
            assert result.status_code == 200 and set(result.json()) == {"session"}
            assert (
                "set-cookie" not in result.headers and "no-store" in result.headers["cache-control"]
            )
            key = result.json()["session"]
            assert key != token and len(key) == 43
            client.headers[web_access.SESSION] = key
            assert api.get("/api/v1/status", headers={web_access.SESSION: key}).status_code in (
                401,
                403,
            )
            other = TestClient(wrapped, base_url=URL, client=("10.1.2.5", 1234))
            assert (
                other.get("/admin/state", headers={**BROWSER, web_access.SESSION: key}).status_code
                == 401
            )
            for peer, base in (("8.8.8.8", URL), ("10.1.2.4", URL.replace("https", "http"))):
                assert (
                    TestClient(wrapped, base_url=base, client=(peer, 1234)).get("/").status_code
                    == 403
                )
            state = client.get("/admin/state")
            assert token not in state.text and SECRET not in state.text
            assert state.json()["service"]["authMode"] == mode
            assert client.get("/admin/settings").status_code == 200
            assert client.get("/api/v1/config").status_code == 403
            assert client.post("/api/v1/auth/token/rotate").status_code == 403
            assert (
                client.post("/api/v1/scans", headers={"Origin": "null"}, json={}).status_code == 403
            )
            assert client.post("/api/v1/scans", json={}).status_code == 202
            assert client.get("/api/v1/events/stream").text == ": connected\n\n"
            assert client.post("/admin/logout").status_code == 200
            assert client.get("/admin/state").status_code == 401
            client.headers[web_access.SESSION] = client.post(login, json=LOGIN).json()["session"]
            now += web_access.LIFETIME
            assert client.get("/admin/state").status_code == 401
            assert AdministratorTokens(store).verify(token)


def test_throttling(account: first_run.Account) -> None:
    client = TestClient(
        web_access.WebAccess(FastAPI(), account), base_url=URL, client=("10.0.0.3", 443)
    )
    for _ in range(5):
        assert client.post("/admin/login", headers=BROWSER, json={}).status_code == 401
    assert client.post("/admin/login", headers=BROWSER, json=LOGIN).status_code == 429


def test_live_tls(
    tmp_path: Path, account: first_run.Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(first_run, "NETWORKS", (IPv4Network("127.0.0.0/8"),))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    local = first_run.generate("127.0.0.1", port, "operator", SECRET)
    path = tmp_path / "console.json"
    path.touch()
    monkeypatch.setattr(first_run.Account, "read", classmethod(lambda cls, path: local))

    async def exercise() -> None:
        with closing(AdministrativeStore()) as store:
            AdministratorTokens(store).bootstrap()
            app = create_app(
                store=store,
                configuration=ConfigurationManager(
                    store, environ={"PITBLU_SIMULATION__ENABLED": "true"}
                ),
            )
            server = GracefulServer(
                uvicorn.Config(
                    app, host="127.0.0.1", port=0, proxy_headers=False, access_log=False
                ),
                app.state.events,
            )
            server.console_path = path
            task = asyncio.create_task(server.serve())
            try:
                async with asyncio.timeout(10):
                    while len(getattr(server, "servers", [])) < 2 and not task.done():
                        await asyncio.sleep(0.02)
                screen = Screen()
                monkeypatch.setattr(first_run, "ACCOUNT", path)
                assert (
                    await asyncio.to_thread(
                        first_run.finish, Terminal(output_stream=screen), upgrade=True
                    )
                    == 0
                )
                assert f"https://127.0.0.1:{port}/" in screen.getvalue()
                assert "sign in" in screen.getvalue()
                assert SECRET not in screen.getvalue() and local.key not in screen.getvalue()
            finally:
                server.should_exit = True
                await task

    asyncio.run(exercise())


def test_unsafe_storage(tmp_path: Path) -> None:
    path = tmp_path / "console.json"
    path.write_text(json.dumps({}))
    path.chmod(0o666)
    with pytest.raises(ValueError):
        first_run.Account.read(path)


@pytest.mark.skipif(sys.platform != "linux", reason="Linux account provisioning")
def test_provision_and_recover(
    account: first_run.Account, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import grp
    from types import SimpleNamespace

    path = tmp_path / "console.json"
    port = tmp_path / "api-port"
    port.write_text("8080")
    monkeypatch.setattr(first_run, "API_PORT", port)
    monkeypatch.setattr(first_run, "ACCOUNT", path)
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(
        grp, "getgrnam", lambda name: SimpleNamespace(gr_gid=tmp_path.stat().st_gid)
    )
    monkeypatch.setattr(os, "chown", lambda *args: None)
    monkeypatch.setattr(sys, "argv", ["first_run"])
    screen = Screen()
    answers = iter(["n", "y"])
    terminal = Terminal(input_stream=screen, output_stream=screen, input_fn=lambda _: next(answers))
    monkeypatch.setattr(first_run, "Terminal", lambda: terminal)
    monkeypatch.setattr(first_run, "configure", lambda *args: account)
    assert first_run.main() == 0
    original = path.read_text()
    assert SECRET not in original
    assert path.stat().st_mode & 0o777 == 0o640
    with pytest.raises(FileExistsError):
        first_run.save(account, path, tmp_path.stat().st_gid, create_only=True)
    assert first_run.main() == 1 and path.read_text() == original
    replacement = first_run.generate(
        account.address, account.port, "changed", "updated test password"
    )
    monkeypatch.setattr(first_run, "configure", lambda *args: replacement)
    assert first_run.main() == 0 and path.read_text() != original
    assert account.key not in screen.getvalue() and account.verifier not in screen.getvalue()
    assert "https://10.1.2.3:8443/" in screen.getvalue()
    assert json.loads(path.read_text())["username"] == "changed"


def test_upgrade_missing_or_unverified_console(
    account: first_run.Account, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "console.json"
    monkeypatch.setattr(first_run, "ACCOUNT", path)
    screen = Screen()
    terminal = Terminal(output_stream=screen)
    assert first_run.finish(terminal, upgrade=True) == first_run.NO_CONSOLE
    path.touch()
    monkeypatch.setattr(first_run.Account, "read", classmethod(lambda cls, path: account))

    def unavailable(current: first_run.Account) -> None:
        raise OSError("connection refused")

    monkeypatch.setattr(first_run, "check", unavailable)
    with pytest.raises(OSError):
        first_run.finish(terminal, upgrade=True)
    assert not screen.getvalue()


CONTROL = "/admin/control"
ACTION = {"action": "rotate", "password": SECRET, "confirm": True}


def signed_in(app: FastAPI, account: first_run.Account, password: str = SECRET) -> TestClient:
    app.state.web_enabled = True
    gateway = web_access.WebAccess(app, account, core=app)
    client = TestClient(
        RequestBounds(gateway, maximum_bytes=8192),
        base_url=URL,
        client=("10.1.2.4", 1234),
        headers=BROWSER,
    )
    client.headers[web_access.SESSION] = client.post(
        "/admin/login", json={**LOGIN, "password": password}
    ).json()["session"]
    return client


def sandbox(store: AdministrativeStore, path: Path) -> FastAPI:
    return create_app(
        store=store, configuration=ConfigurationManager(store, yaml_path=path, environ={})
    )


def switch(client: TestClient, field: str, value: bool, *, confirmed: bool = True) -> int:
    version = client.get("/admin/settings").json()["version"]
    headers = {"If-Match": f'"{version}"'}
    if confirmed:
        headers["X-PitBlu-Confirm"] = field
    return client.patch(
        "/admin/settings", headers=headers, json={"values": {field: value}}
    ).status_code


@pytest.mark.parametrize("mode", ["none", "token"])
def test_access_switches(tmp_path: Path, account: first_run.Account, mode: str) -> None:
    path = tmp_path / "configuration.yaml"
    path.write_text(f"auth: {{mode: {mode}}}\nsimulation: {{enabled: true}}\nmqtt: {{tls: true}}")
    with closing(AdministrativeStore()) as store:
        store.put_secret("mqtt.password", "do-not-display", "test")
        token = AdministratorTokens(store).bootstrap() if mode == "token" else ""
        auth = {"Authorization": "Bearer " + token} if token else {}
        key = "server.api_enabled"
        app = sandbox(store, path)
        with TestClient(
            app, base_url="http://127.0.0.1:8080", client=("127.0.0.1", 1234), headers=auth
        ) as api:
            client = signed_in(app, account)
            assert api.get("/api/v1/status").status_code == 200
            assert (
                api.patch(
                    "/api/v1/config", json={"values": {key: False}}, headers={"If-Match": '"0"'}
                ).status_code
                == 422
            )
            assert switch(client, key, False, confirmed=False) == 422
            assert switch(client, key, False) == 200
            assert switch(client, "mqtt.enabled", True) == 200
            saved = client.get("/admin/settings")
            assert "do-not-display" not in saved.text
            assert saved.json()["settings"][key]["running"] is True
            assert saved.json()["settings"][key]["value"] is False
            assert saved.json()["settings"]["mqtt.enabled"]["value"] is True
            assert switch(client, "mqtt.enabled", False) == 200
            assert store.get_secret("mqtt.password") == "do-not-display"
        app = sandbox(store, path)
        with TestClient(
            app, base_url="http://127.0.0.1:8080", client=("127.0.0.1", 1234), headers=auth
        ) as api:
            assert app.state.startup.mqtt.tls
            assert api.get("/health").status_code == 200
            for route in [
                "/api/v1/status",
                "/api/v1/events/stream",
                "/docs",
                "/ready",
                "/admin/state",
            ]:
                assert api.get(route, headers={"X-PitBlu-Console": "1"}).status_code == 403
            assert api.post("/api/v1/scans", json={}).status_code == 403
            client = signed_in(app, account)
            assert client.get("/admin/state").json()["apiEnabled"] is False
            assert client.get("/api/v1/events/stream").status_code == 403
            assert client.get("/api/v1/status").status_code == 403
            assert client.post("/api/v1/scans", json={}).status_code == 202
            assert switch(client, key, True) == 200
            response = client.post(CONTROL, json=ACTION)
            if mode == "none":
                assert (
                    response.status_code == 409
                    and not AdministratorTokens(store).status().configured
                )
            else:
                assert response.headers["cache-control"] == "no-store"
                replacement = response.json()["token"]
                assert replacement not in client.get("/admin/state").text
        app = sandbox(store, path)
        with TestClient(app, base_url="http://127.0.0.1:8080", client=("127.0.0.1", 1234)) as api:
            assert app.state.startup.auth.mode == mode
            if mode == "token":
                assert api.get("/api/v1/status", headers=auth).status_code == 401
                auth = {"Authorization": "Bearer " + replacement}
            assert api.get("/api/v1/status", headers=auth).status_code == 200


def test_password_revocation(tmp_path: Path, account: first_run.Account) -> None:
    path = tmp_path / "settings.yaml"
    path.write_text("simulation: {enabled: true}\nauth: {mode: none}")
    new = "a new test passphrase"
    change = {**ACTION, "action": "password", "newPassword": new, "repeat": new}
    db = tmp_path / "state.db"
    with closing(AdministrativeStore(db)) as store:
        app = sandbox(store, path)
        client = signed_in(app, account)
        other = client.post("/admin/login", json=LOGIN).json()["session"]
        for bad in ({"repeat": "wrong"}, {"newPassword": "short", "repeat": "short"}):
            assert client.post(CONTROL, json=change | bad).status_code == 422
        response = client.post(CONTROL, json=change)
        assert response.json() == {"signedOut": True} and new not in response.text
        assert client.get("/admin/state").status_code == 401
        assert (
            client.post(CONTROL, json=ACTION, headers={web_access.SESSION: other}).status_code
            == 401
        )
        assert client.post("/admin/login", json=LOGIN).status_code == 401
    with closing(AdministrativeStore(db)) as store:
        app = sandbox(store, path)
        client = signed_in(app, account, new)
        assert client.post("/admin/login", json=LOGIN).status_code == 401
        store.put_secret("console.password." + account.salt, "broken", "test")
        with pytest.raises(ValueError):
            signed_in(app, account)
        assert signed_in(app, first_run.generate("10.1.2.3", 8443, "operator", SECRET))


def test_control_guards(
    tmp_path: Path, account: first_run.Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "settings.yaml"
    path.write_text("simulation: {enabled: true}\nauth: {mode: none}")
    calls = []

    async def execute(action: str, simulated: bool) -> bool:
        calls.append(action)
        assert simulated
        return action == "restart"

    monkeypatch.setattr(appliance, "execute", execute)
    with closing(AdministrativeStore()) as store:
        app = sandbox(store, path)
        client = signed_in(app, account)
        body = ACTION | {"action": "restart"}
        for bad in [
            {"Origin": "null"},
            {"Host": "example.org"},
            {"Sec-Fetch-Site": "cross-site"},
            {web_access.SESSION: ""},
        ]:
            assert client.post(CONTROL, json=body, headers=bad).status_code in {401, 403}
        assert client.post("/api/v1/devices/test/reconnect").status_code == 403
        assert client.post(CONTROL, json=body | {"confirm": False}).status_code == 422
        assert client.post(CONTROL, json=body | {"password": "bad"}).status_code == 403
        assert client.post(CONTROL, json=body | {"action": "other"}).status_code == 409
        assert not calls
        assert client.post(CONTROL, json=body).status_code == 202
        assert client.post(CONTROL, json=body | {"action": "bluetooth"}).status_code == 409
        assert client.post(CONTROL, json=body).status_code == 429
        assert calls == ["restart", "bluetooth"]


def test_appliance_operations(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(appliance, "BOOT", tmp_path / "boot")
    monkeypatch.setattr(appliance, "MODEL", tmp_path / "model")
    monkeypatch.setattr(appliance, "RFKILL", tmp_path)
    monkeypatch.setattr(appliance, "hostname", lambda: "gateway")
    monkeypatch.setenv("PITBLU_MANAGED", "true")
    monkeypatch.setenv("INVOCATION_ID", "a" * 32)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(platform, "freedesktop_os_release", lambda: {"PRETTY_NAME": "test"})
    calls: list[tuple[str, ...]] = []

    async def read(*args: str) -> str:
        calls.append(args)
        if args[-1] == "show":
            return "Powered: yes" if appliance.POWER in calls else "Powered: no"
        return ""

    monkeypatch.setattr(appliance, "_read", read)
    assert not asyncio.run(appliance.execute("restart", False))
    appliance.BOOT.write_text("b" * 32)
    info = appliance.identity()
    assert info["boot"] and info["invocation"] and info["boot"] != info["invocation"]
    assert not asyncio.run(appliance.execute("reboot", False))
    appliance.MODEL.write_text("Raspberry Pi fixture\0")
    assert not asyncio.run(appliance.execute("bluetooth", False))
    assert not asyncio.run(appliance.execute("restart something", False))
    radio = tmp_path / "rfkill1"
    radio.mkdir()
    (radio / "type").write_text("bluetooth")
    for flag in ["hard", "soft"]:
        (radio / "soft").write_text("0")
        (radio / "hard").write_text("0")
        (radio / flag).write_text("1")
        assert not asyncio.run(appliance.execute("bluetooth", False))
    (radio / "soft").write_text("0")
    assert not asyncio.run(appliance.execute("bluetooth", True))
    assert calls == []
    assert asyncio.run(appliance.execute("bluetooth", False))
    assert calls[1] == appliance.POWER
    assert asyncio.run(appliance.execute("reboot", True))
    assert asyncio.run(appliance.execute("restart", True))
    assert calls[-2:] == [appliance.REBOOT, appliance.RESTART]


def test_physical_preflight(
    tmp_path: Path, account: first_run.Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "settings.yaml"
    path.write_text("simulation: {enabled: true}\nauth: {mode: none}")
    key = "simulation.enabled"
    with closing(AdministrativeStore()) as store:
        monkeypatch.setattr(appliance, "hostname", lambda: "pitblu-dev")
        app = sandbox(store, path)
        client = signed_in(app, account)
        assert client.get("/admin/state").json()["gateway"]["simulatorOnly"]
        assert switch(client, key, False) == 409
        monkeypatch.setattr(appliance, "hostname", lambda: "gateway")
        monkeypatch.setattr(appliance, "radio_clear", lambda: False)
        assert switch(client, key, False) == 409
        monkeypatch.setattr(appliance, "radio_clear", lambda: True)

        async def powered() -> bool:
            return on

        monkeypatch.setattr(appliance, "powered", powered)
        on = False
        assert switch(client, key, False) == 409
        on = True
        assert switch(client, key, False) == 200
        assert not ConfigurationManager(store, yaml_path=path).config.simulation.enabled
        assert app.state.startup.simulation.enabled
        assert switch(client, key, True) == 200


def test_action_race(
    tmp_path: Path, account: first_run.Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "settings.yaml"
    path.write_text("simulation: {enabled: true}")
    with closing(AdministrativeStore()) as store:
        original = AdministratorTokens(store).bootstrap()
        app = sandbox(store, path)
        client = signed_in(app, account)
        entered = threading.Event()
        release = threading.Event()

        def verify(self: first_run.Account, name: str, password: str) -> bool:
            entered.set()
            return release.wait(5)

        monkeypatch.setattr(first_run.Account, "verify", verify)
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(client.post, CONTROL, json=ACTION)
            try:
                assert entered.wait(5)
                assert client.post(CONTROL, json=ACTION).status_code == 429
                assert client.post("/admin/login", json=LOGIN).status_code == 429
                assert client.post("/admin/logout").status_code == 200
            finally:
                release.set()
            assert pending.result().status_code == 401
        assert AdministratorTokens(store).verify(original)
