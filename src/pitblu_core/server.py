"""Close SSE responses before Uvicorn waits for HTTP request drainage."""

import asyncio
import logging
import socket
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from uvicorn.protocols.http.h11_impl import H11Protocol

from pitblu_core.events import EventBus
from pitblu_core.first_run import Account
from pitblu_core.security import RequestBounds
from pitblu_core.web_access import WebAccess


class GracefulServer(uvicorn.Server):
    def __init__(self, config: uvicorn.Config, events: EventBus) -> None:
        super().__init__(config)
        self.events = events

        self.console_path: Path | None = None

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        if self.console_path is None:
            await super().startup(sockets)
            return
        try:
            self.console_path.lstat()
        except FileNotFoundError:
            await super().startup(sockets)
            return
        # A configured console never falls back to HTTP on certificate or bind failure.
        if not isinstance(self.config.app, FastAPI):
            raise TypeError("Expected Core application")
        self.config.app.state.web_enabled = True
        await super().startup(sockets)
        if self.should_exit:
            return
        try:
            account = Account.read(self.console_path)
            await self.start_console(account)
        except (OSError, ValueError, TypeError):
            logging.getLogger("uvicorn.error").error(
                "HTTPS console unavailable. Check the protected console file, address and port."
            )

    async def start_console(self, account: Account) -> None:
        web = WebAccess(
            self.config.loaded_app,
            account,
            core=self.config.app if isinstance(self.config.app, FastAPI) else None,
        )
        config = uvicorn.Config(
            RequestBounds(web, maximum_bytes=8192),
            ws="none",
            access_log=False,
            proxy_headers=False,
            lifespan="off",
            log_config=None,
            limit_concurrency=32,
            h11_max_incomplete_event_size=16384,
        )
        config.load()
        # Share the API event loop, service state and graceful shutdown, never its routes directly.
        listener = await asyncio.get_running_loop().create_server(
            lambda: H11Protocol(config, self.server_state, {}),
            account.address,
            account.port,
            ssl=account.context(),
            ssl_handshake_timeout=5,
        )
        self.servers.append(listener)

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        self.events.close_streams()
        await super().shutdown(sockets=sockets)
