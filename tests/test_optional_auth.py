import asyncio
import io
import socket
import sys
from contextlib import closing
from pathlib import Path

import pytest
import uvicorn
import yaml
from fastapi.testclient import TestClient

from pitblu_core.api import create_app
from pitblu_core.api_client import ApiClient, ApiError, ApiResponse, administrator_mode
from pitblu_core.auth import AdministratorTokens
from pitblu_core.config_cli import main as configure
from pitblu_core.configuration import ConfigurationManager
from pitblu_core.deployment import main, startup_configuration
from pitblu_core.server import GracefulServer
from pitblu_core.storage import AdministrativeStore
from pitblu_core.system_checks import CommandResult


@pytest.mark.parametrize(
    "document",
    [
        "",
        "[]",
        "auth: [",
        "auth: {mode: null}",
        "auth: {mode: disabled}",
        "auth: {mode: false}",
        "auth: {mode: ''}",
        "auth: {mode: other}",
        "auth: {mode: token, mode: none}",
        "auth: {mode: token}\nauth: {mode: none}",
        "auth: {mode: none}\nserver: {bind: '0.0.0.0'}",
        "auth: {mode: none}\nserver: {bind: '::'}",
        "auth: {mode: none}\nserver: {bind: '192.0.2.1'}",
    ],
)
def test_invalid_startup(tmp_path: Path, document: str) -> None:
    path = tmp_path / "config.yaml"
    path.write_text(document)
    with closing(AdministrativeStore()) as store:
        AdministratorTokens(store).bootstrap()
        with pytest.raises((ValueError, yaml.YAMLError)):
            startup_configuration(store, {"PITBLU_CONFIG_FILE": str(path)})


def test_missing_and_invalid_credentials() -> None:
    with closing(AdministrativeStore()) as store:
        assert ConfigurationManager(store, environ={}).config.auth.mode == "token"
        for record in [None, b"", b"short"]:
            if record is not None:
                store.set_auth_record(b"x" * 16, record, "fixture")
            with pytest.raises(ValueError, match="bootstrap"):
                startup_configuration(store, {})
            with pytest.raises(ValueError, match="bootstrap"):
                create_app(store=store)
        with pytest.raises(ValueError):
            startup_configuration(store, {"PITBLU_AUTH__MODE": "none"})


@pytest.mark.parametrize("host", ["127.0.0.1", "::1"])
def test_local_admin_and_transitions(tmp_path: Path, host: str) -> None:
    path = tmp_path / "config.yaml"
    db = tmp_path / "state.sqlite3"
    env = {
        "PITBLU_MANAGED": "true",
        "PITBLU_CONFIG_FILE": str(path),
        "PITBLU_SIMULATION__ENABLED": "true",
    }
    local = f"auth: {{mode: none}}\nserver: {{bind: '{host}'}}"
    path.write_text(local)
    url = "http://[::1]" if host == "::1" else "http://127.0.0.1"
    with closing(AdministrativeStore(db)) as store:
        config = startup_configuration(store, env)
        app = create_app(store=store, configuration=config)
        with TestClient(
            app,
            base_url="http://localhost",
            headers={"Host": url.removeprefix("http://")},
            client=(host, 1234),
        ) as api:
            assert api.get("/health").headers["X-PitBlu-Auth-Mode"] == "none"
            assert api.get("/api/v1/diagnostics").json()["authMode"] == "none"
            for route in [
                "/ready",
                "/api/v1/devices",
                "/api/v1/config",
                "/openapi.json",
                "/docs",
                "/redoc",
            ]:
                assert api.get(route).status_code == 200
            for headers in [
                {"Origin": "null"},
                {"Origin": url},
                {"Host": "example.org"},
                {"Sec-Fetch-Site": "cross-site"},
                {"Referer": "https://example.org"},
            ]:
                assert api.post("/api/v1/scans", json={}, headers=headers).status_code == 403
            assert api.post("/api/v1/auth/token/rotate").status_code == 409
            for values in [{"auth.mode": "token"}, {"server.bind": "0.0.0.0"}]:
                assert (
                    api.patch(
                        "/api/v1/config", headers={"If-Match": '"1"'}, json={"values": values}
                    ).status_code
                    == 422
                )
            assert (
                api.put("/api/v1/config/secrets/mqtt.password", content=b"x" * 20000).status_code
                == 413
            )
        with TestClient(
            app,
            base_url="http://localhost",
            headers={"Host": url.removeprefix("http://")},
            client=("192.0.2.1", 1234),
        ) as remote:
            assert remote.get("/ready").status_code == 403
        assert store.auth_record() is None
        with pytest.raises(ValueError):
            startup_configuration(store, env | {"PITBLU_SERVER__BIND": "0.0.0.0"})
        path.write_text("auth: {mode: token}")
        with pytest.raises(ValueError):
            startup_configuration(store, env)
        token = AdministratorTokens(store).bootstrap()
        store.replace_config({"auth.mode": '"token"', "server.port": "8090"}, 1)
        store.put_secret("mqtt.password", "fixture", "fixture")
    with closing(AdministrativeStore(db)) as store:
        path.write_text(local)
        assert startup_configuration(store, env).config.auth.mode == "none"
        assert (
            startup_configuration(store, env | {"PITBLU_AUTH__MODE": "token"}).config.auth.mode
            == "token"
        )
        path.write_text("auth: {mode: token}")
        config = startup_configuration(store, env)
        assert config.config.server.port == 8090
        assert store.get_secret("mqtt.password") == "fixture"
        with TestClient(create_app(store=store, configuration=config)) as api:
            assert api.get("/api/v1/events/stream").status_code == 401
            assert api.get("/ready", headers={"Authorization": "Bearer wrong"}).status_code == 401
            assert (
                api.get("/ready", headers={"Authorization": "Bearer " + token}).status_code == 200
            )
        path.write_text(local)
        store.replace_config({"server.bind": '"0.0.0.0"'}, 2)
        with pytest.raises(ValueError):
            startup_configuration(store, env)
        store.replace_config({"auth.mode": '"none"'}, 3)
        with pytest.raises(ValueError):
            startup_configuration(store, env)


def test_unattended_provision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    database = tmp_path / "state.sqlite3"
    output = tmp_path / "private"
    monkeypatch.setattr(sys, "argv", ["pitblu-state", "initialise", str(database)])
    main()
    monkeypatch.setattr(sys, "argv", ["pitblu-state", "provision", str(database), str(output)])
    main()
    token = output.read_text().strip()
    assert token and token not in capsys.readouterr().out
    with pytest.raises(FileExistsError):
        main()
    with closing(AdministrativeStore(database)) as store:
        assert AdministratorTokens(store).verify(token)


@pytest.mark.parametrize("host", ["127.0.0.1", "::1"])
def test_real_local_stream_and_client(tmp_path: Path, host: str) -> None:
    async def exercise() -> None:
        path = tmp_path / "config.yaml"
        path.write_text(
            "auth: {mode: none}\nsimulation: {enabled: true}\nserver:\n  bind: '" + host + "'"
        )
        ipv6 = host == "::1"
        with (
            closing(AdministrativeStore()) as store,
            socket.socket(socket.AF_INET6 if ipv6 else socket.AF_INET) as listener,
        ):
            listener.bind((host, 0))
            port = listener.getsockname()[1]
            config = startup_configuration(store, {"PITBLU_CONFIG_FILE": str(path)})
            app = create_app(store=store, configuration=config)
            server = GracefulServer(
                uvicorn.Config(app, access_log=False, proxy_headers=False), app.state.events
            )
            task = asyncio.create_task(server.serve(sockets=[listener]))
            try:
                async with asyncio.timeout(10):
                    while not server.started:
                        await asyncio.sleep(0.01)
                    client = ApiClient(port=port, ipv6=ipv6)
                    options = ["--ipv6"] if ipv6 else []
                    assert (
                        await asyncio.to_thread(configure, [*options, "--port", str(port), "show"])
                        == 0
                    )
                    assert (await asyncio.to_thread(client.get, "/health")).auth_mode == "none"
                    reader, writer = await asyncio.open_connection(host, port)
                    try:
                        writer.write(
                            b"GET /api/v1/events/stream HTTP/1.1\r\nHost: localhost\r\n\r\n"
                        )
                        await writer.drain()
                        assert b"200 OK" in await reader.readuntil(b"\r\n\r\n")
                        await asyncio.to_thread(client.post, "/api/v1/scans", {"duration": 0.1})
                        assert b"operation.state" in await reader.readuntil(b"operation.state")
                    finally:
                        writer.close()
                        await writer.wait_closed()
            finally:
                server.should_exit = True
                await asyncio.wait_for(task, 5)

    asyncio.run(exercise())


@pytest.mark.parametrize(("bind", "family"), [("::1", "6"), ("127.0.0.1", "4")])
def test_managed_endpoint(
    tmp_path: Path,
    bind: str,
    family: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "config.yaml"
    path.write_text(f"auth: {{mode: none}}\nserver: {{bind: '{bind}'}}")
    database = tmp_path / "state.sqlite3"
    AdministrativeStore(database).close()
    monkeypatch.setenv("PITBLU_MANAGED", "true")
    monkeypatch.setenv("PITBLU_CONFIG_FILE", str(path))
    monkeypatch.setenv("PITBLU_SERVER__PORT", "8091")
    monkeypatch.setattr(sys, "argv", ["pitblu-state", "runtime-endpoint", str(database)])
    main()
    assert capsys.readouterr().out.strip() == family + " 8091"


def test_offline_recovery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class Terminal(io.StringIO):
        def isatty(self) -> bool:
            return True

    database = tmp_path / "state.sqlite3"
    with closing(AdministrativeStore(database)) as store:
        old = AdministratorTokens(store).bootstrap()
        store.put_secret("mqtt.password", "fixture", "fixture")
    output = Terminal()
    monkeypatch.setattr(sys, "stdout", output)
    monkeypatch.setattr(sys, "argv", ["pitblu-state", "recover", str(database)])
    main()
    new = output.getvalue().splitlines()[-1]
    with closing(AdministrativeStore(database)) as store:
        assert AdministratorTokens(store).verify(new)
        assert not AdministratorTokens(store).verify(old)
        assert store.get_secret("mqtt.password") == "fixture"


@pytest.mark.parametrize(
    "health",
    [
        ApiResponse(401, {"status": "ok"}, auth_mode="none"),
        ApiResponse(200, {}, auth_mode="none"),
        ApiResponse(200, {"status": "ok"}, auth_mode="invalid"),
    ],
)
def test_discovery_fails_closed(health: ApiResponse) -> None:
    with pytest.raises(ApiError):
        administrator_mode(health)


@pytest.mark.parametrize("mode", ["token", "none"])
def test_recorder_preserves_broker_prompts(monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    from scripts import physical_soak

    prompts: list[str] = []

    class FakeClient:
        def __init__(self, *, token: str | None = None) -> None:
            self.has_token = bool(token)

        def get(self, path: str, *, authenticated: bool = True) -> ApiResponse:
            if path == "/health":
                assert not authenticated
                return ApiResponse(200, {"status": "ok"}, auth_mode=mode)
            assert path == "/api/v1/devices" and self.has_token == (mode == "token")
            return ApiResponse(200, [])

    def prompt(label: str) -> str:
        prompts.append(label)
        return "fixture"

    monkeypatch.setattr(physical_soak, "ApiClient", FakeClient)
    monkeypatch.setattr(physical_soak, "getpass", prompt)
    with pytest.raises(SystemExit, match="exactly one"):
        asyncio.run(physical_soak.main())
    assert prompts[-2:] == ["MQTT subscriber username: ", "MQTT subscriber password: "]
    assert ("Administrator token: " in prompts) == (mode == "token")


@pytest.mark.parametrize("mode", ["token", "none"])
def test_openapi_matches_route_security(tmp_path: Path, mode: str) -> None:
    config = tmp_path / "config.yaml"
    config.write_text(f"auth: {{mode: {mode}}}\nsimulation: {{enabled: true}}")
    with closing(AdministrativeStore()) as store:
        headers = {}
        if mode == "token":
            headers["Authorization"] = "Bearer " + AdministratorTokens(store).bootstrap()
        app = create_app(
            store=store,
            configuration=startup_configuration(store, {"PITBLU_CONFIG_FILE": str(config)}),
        )
        with TestClient(app, base_url="http://localhost", client=("127.0.0.1", 1234)) as api:
            assert api.get("/health").status_code == 200
            for path in ["/ready", "/openapi.json", "/docs", "/redoc"]:
                assert api.get(path).status_code == (401 if mode == "token" else 200)
            schema = api.get("/openapi.json", headers=headers).json()
            schemes = schema["components"].get("securitySchemes", {})
            assert schemes == (
                {"AdministratorBearer": {"type": "http", "scheme": "bearer"}}
                if mode == "token"
                else {}
            )
            for path, methods in schema["paths"].items():
                for operation in methods.values():
                    assert operation.get("security", []) == (
                        [{"AdministratorBearer": []}]
                        if path != "/health" and mode == "token"
                        else []
                    )
            rotation = "/api/v1/auth/token/rotate"
            expected = 200 if mode == "token" else 409
            responses = schema["paths"][rotation]["post"]["responses"]
            assert str(expected) in responses
            assert api.post(rotation, headers=headers).status_code == expected
            if mode == "none":
                assert "200" not in responses
                for path in ["/docs", "/redoc"]:
                    assert api.get(path, headers={"Sec-Fetch-Site": "none"}).status_code == 403


@pytest.mark.parametrize(
    ("document", "message"),
    [
        (None, "Startup file missing"),
        ("auth: [hidden-marker", "Invalid YAML"),
        ("auth: {mode: hidden-marker}", "Invalid authentication mode"),
        ("auth: {mode: null}", "Invalid authentication mode"),
        ("auth: {mode: none}\nserver: {bind: '0.0.0.0'}", "Use loopback"),
        ("auth: {mode: none}\nserver: {bind: '192.0.2.25'}", "Use loopback"),
        ("server: {port: 8091}", "credential missing"),
        ("auth: {mode: token}", "credential missing"),
    ],
)
def test_safe_startup_boundaries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, document: str | None, message: str
) -> None:
    from pitblu_core.api import run

    path = tmp_path / "hidden-marker.yaml"
    db = tmp_path / "state.sqlite3"
    with closing(AdministrativeStore(db)) as store:
        if document == "auth: {mode: token}":
            store.set_auth_record(b"bad", b"hidden-marker", "fixture")
    if document is not None:
        path.write_text(document)
    monkeypatch.setenv("PITBLU_CONFIG_FILE", str(path))
    monkeypatch.setenv("PITBLU_DATABASE_PATH", str(db))
    monkeypatch.setenv("PITBLU_MANAGED", "true")
    monkeypatch.setattr(sys, "argv", ["pitblu-state", "runtime-endpoint", str(db)])
    monkeypatch.setattr(GracefulServer, "run", lambda self: pytest.fail("unexpected startup"))
    for command in (run, main):
        with pytest.raises(SystemExit, match=message) as result:
            command()
        for private in ["hidden-marker", "192.0.2.25", "0.0.0.0", str(db)]:
            assert private not in str(result.value)


def test_legacy_yaml_requires_explicit_migration(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    env = {"PITBLU_CONFIG_FILE": str(path), "PITBLU_AUTH__MODE": "token"}
    with closing(AdministrativeStore()) as store:
        token = AdministratorTokens(store).bootstrap()
        store.replace_config({"auth.mode": '"token"'}, 1)
        path.write_text("auth: {mode: disabled}")
        with pytest.raises(ValueError):
            startup_configuration(store, env)
        path.write_text("auth: {mode: token}")
        assert startup_configuration(store, env).config.auth.mode == "token"
        assert AdministratorTokens(store).verify(token)


@pytest.mark.parametrize(
    "radio", ["Powered: no\nPowerState: off-blocked", "missing", "Powered: yes"]
)
@pytest.mark.parametrize("layer", ["yaml", "environment", "persisted", "physical", "override-off"])
def test_managed_upgrade_adapter(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    radio: str,
    layer: str,
) -> None:
    path = tmp_path / "config.yaml"
    db = tmp_path / "state.sqlite3"
    enabled = layer in {"yaml", "override-off"}
    path.write_text(f"simulation: {{enabled: {enabled}}}\nserver: {{port: 8100}}")
    monkeypatch.setenv("PITBLU_CONFIG_FILE", str(path))
    monkeypatch.setenv("PITBLU_DATABASE_PATH", str(db))
    monkeypatch.setenv("PITBLU_MANAGED", "true")
    if layer in {"environment", "persisted", "override-off"}:
        monkeypatch.setenv(
            "PITBLU_SIMULATION__ENABLED", "false" if layer == "persisted" else "true"
        )
    with closing(AdministrativeStore(db)) as store:
        token = AdministratorTokens(store).bootstrap()
        store.put_secret("mqtt.password", "private-value", "fixture")
        if layer in {"persisted", "override-off"}:
            ConfigurationManager(store, environ={}).update(
                {"simulation.enabled": layer == "persisted"}, 1
            )
    before = db.read_bytes()
    simulated = layer not in {"physical", "override-off"}

    def probe(*args: object, **kwargs: object) -> CommandResult:
        assert not simulated
        return CommandResult(127 if radio == "missing" else 0, radio)

    monkeypatch.setattr("pitblu_core.system_checks.CommandRunner.run", probe)
    monkeypatch.setattr(sys, "argv", ["pitblu-state", "upgrade-check", str(db)])
    if not simulated and radio != "Powered: yes":
        with pytest.raises(SystemExit, match="Physical upgrade requires Bluetooth"):
            main()
        assert capsys.readouterr().out == ""
    else:
        main()
        assert capsys.readouterr().out == ("simulated" if simulated else "physical") + "\n"
    assert db.read_bytes() == before
    with closing(AdministrativeStore(db, read_only=True)) as store:
        assert AdministratorTokens(store).verify(token)
        assert store.get_secret("mqtt.password") == "private-value"
