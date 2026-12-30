"""HTTPS-only admission for the browser subset of Core."""

import asyncio
import secrets
from time import monotonic

from fastapi import Request, Response
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from pitblu_core import console
from pitblu_core.first_run import Account, private
from pitblu_core.security import RateLimit

SESSION = "x-pitblu-session"
LIFETIME = 1800


class WebAccess:
    def __init__(self, app: ASGIApp, account: Account) -> None:
        self.app = app
        self.account = account
        self.limit = RateLimit(5)
        self.job: asyncio.Task[bool] | None = None
        self.sessions: dict[str, tuple[str, float]] = {}

    async def login(self, request: Request, peer: str) -> Response:
        if request.headers.getlist("content-type") != ["application/json"]:
            return Response(status_code=415)
        if self.job and not self.job.done():
            return Response(status_code=429)
        if retry := self.limit.retry_after():
            return Response(status_code=429, headers={"Retry-After": str(retry)})
        try:
            data = await request.json()
            if not isinstance(data, dict) or set(data) != {"username", "password"}:
                return Response(status_code=401)
            name, password = data["username"], data["password"]
            if (
                not isinstance(name, str)
                or not isinstance(password, str)
                or len(name) > 64
                or len(password) > 128
            ):
                return Response(status_code=401)
            self.job = asyncio.create_task(asyncio.to_thread(self.account.verify, name, password))
            if not await asyncio.shield(self.job):
                return Response(status_code=401)
        except (ValueError, RecursionError):
            return Response(status_code=401)
        session = secrets.token_urlsafe(32)
        if len(self.sessions) >= 4:
            del self.sessions[next(iter(self.sessions))]
        self.sessions[session] = peer, monotonic() + LIFETIME
        return JSONResponse({"session": session})

    async def admit(self, request: Request) -> Response | None:
        peer = request.client
        headers = request.headers
        path = request.scope["path"]
        if (
            not peer
            or not private(peer.host)
            or request.scope["scheme"] != "https"
            or "authorization" in headers
            or not console.admitted(request, self.account.port, https_host=self.account.host)
        ):
            return Response(status_code=403)
        if path in console.ASSETS:
            return console.asset(path, "password")
        if path == "/admin/login":
            return await self.login(request, peer.host)
        keys = headers.getlist(SESSION)
        if len(keys) != 1 or keys[0] not in self.sessions:
            return Response(status_code=401)
        address, expires = self.sessions[keys[0]]
        if address != peer.host or expires <= monotonic():
            return Response(status_code=401)
        if path == "/admin/logout":
            del self.sessions[keys[0]]
            return JSONResponse({})
        return None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        result = await self.admit(Request(scope, receive))
        if result is not None:
            result.headers["Cache-Control"] = "no-store"
            result.headers["X-Content-Type-Options"] = "nosniff"
            await result(scope, receive, send)
            return
        # This marker is internal to the HTTPS listener, never an HTTP header.
        await self.app(dict(scope, pitblu_web=True), receive, send)
