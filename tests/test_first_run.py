import asyncio
import io
import json
import os
import socket
import sys
from contextlib import closing
from ipaddress import IPv4Network
from pathlib import Path

import pytest
import uvicorn
from fastapi import FastAPI
from fastapi.testclient import TestClient

from pitblu_core import first_run, web_access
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
