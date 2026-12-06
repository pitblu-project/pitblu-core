import asyncio
import socket
from pathlib import Path

import pytest
import uvicorn
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.responses import StreamingResponse

from pitblu_core import __version__
from pitblu_core.api import run
from pitblu_core.auth import AdministratorTokens
from pitblu_core.events import EventBus
from pitblu_core.server import GracefulServer
from pitblu_core.storage import AdministrativeStore


def test_server_entry_point_runs_with_valid_managed_configuration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    database_path = tmp_path / "state.sqlite3"
    config_path = tmp_path / "config.yaml"
    config_path.write_text('server:\n  port: "8091"\nauth:\n  mode: token\n')
    store = AdministrativeStore(database_path)
    try:
        token = AdministratorTokens(store).bootstrap()
    finally:
        store.close()
    monkeypatch.setenv("PITBLU_CONFIG_FILE", str(config_path))
    monkeypatch.setenv("PITBLU_DATABASE_PATH", str(database_path))
    monkeypatch.setenv("PITBLU_MANAGED", "true")
    monkeypatch.setenv("PITBLU_SIMULATION__ENABLED", "true")
    versions: list[str] = []

    def serve(server: GracefulServer) -> None:
        assert server.config.port == 8091
        assert server.config.host == "127.0.0.1"
        app = server.config.app
        assert isinstance(app, FastAPI)
        with TestClient(app) as client:
            assert client.get("/api/v1/config").status_code == 401
            response = client.get("/api/v1/status", headers={"Authorization": f"Bearer {token}"})
            assert response.status_code == 200
            versions.append(response.json()["version"])

    monkeypatch.setattr(GracefulServer, "run", serve)
    run()

    assert versions == [__version__]
    assert capsys.readouterr().out == ""


def test_server_entry_point_rejects_invalid_managed_configuration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PITBLU_DATABASE_PATH", str(tmp_path / "state.sqlite3"))
    monkeypatch.setenv("PITBLU_MANAGED", "true")
    monkeypatch.setenv("PITBLU_AUTH__MODE", "disabled")

    def unexpected_serve(_server: GracefulServer) -> None:
        pytest.fail("The server must not start with disabled managed authentication")

    monkeypatch.setattr(GracefulServer, "run", unexpected_serve)
    with pytest.raises(SystemExit, match="inspect safe configuration and diagnostics"):
        run()

    assert capsys.readouterr().out == ""


def test_shutdown_drains_active_sse_without_cancellation(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def exercise() -> None:
        events = EventBus()
        app = FastAPI()

        @app.get("/events")
        async def stream() -> StreamingResponse:
            return StreamingResponse(events.stream(), media_type="text/event-stream")

        server = GracefulServer(
            uvicorn.Config(app, access_log=False, timeout_graceful_shutdown=1), events
        )
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            task = asyncio.create_task(server.serve(sockets=[listener]))
            try:
                async with asyncio.timeout(5):
                    while not server.started:
                        await asyncio.sleep(0.01)
                    reader, writer = await asyncio.open_connection(
                        "127.0.0.1", listener.getsockname()[1]
                    )
                    try:
                        writer.write(b"GET /events HTTP/1.1\r\nHost: localhost\r\n\r\n")
                        await writer.drain()
                        headers = await reader.readuntil(b"\r\n\r\n")
                        assert b"200 OK" in headers
                        server.should_exit = True
                        body = await reader.read()
                        assert body.endswith(b"0\r\n\r\n")
                        await task
                    finally:
                        writer.close()
                        await writer.wait_closed()
            finally:
                server.should_exit = True
                await asyncio.wait_for(task, 5)
        assert "timeout graceful shutdown exceeded" not in caplog.text

    asyncio.run(exercise())
