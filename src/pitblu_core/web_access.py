"""HTTPS-only admission for the browser subset of Core."""

import asyncio
import re
import secrets
from dataclasses import replace
from time import monotonic

from fastapi import FastAPI, Request, Response
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from pitblu_core import appliance, console
from pitblu_core.first_run import Account, digest, private, valid_password
from pitblu_core.models import utc_now
from pitblu_core.security import RateLimit
from pitblu_core.service import ResourceNotFoundError, StateConflictError

SESSION = "x-pitblu-session"
LIFETIME = 1800


class WebAccess:
    def __init__(self, app: ASGIApp, account: Account, *, core: FastAPI | None = None) -> None:
        self.app = app
        self.core = core
        # Local recovery creates a fresh root-owned bootstrap identity. For this
        # generation a saved verifier always supersedes the bootstrap password.
        self.credential = "console.password." + account.salt
        if core is not None:
            saved = core.state.database.get_secret(self.credential)
            if saved is not None:
                if not re.fullmatch("[0-9a-f]{32}:[0-9a-f]{64}", saved):
                    raise ValueError("Invalid console verifier")
                salt, verifier = saved.split(":")
                account = replace(account, salt=salt, verifier=verifier)
        self.account = account
        self.controls = RateLimit(5)
        self.lock = asyncio.Lock()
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

    async def control(self, request: Request, key: str) -> Response:
        if self.core is None or request.headers.getlist("content-type") != ["application/json"]:
            return Response(status_code=403)
        state = self.core.state
        if retry := self.controls.retry_after():
            return Response(status_code=429, headers={"Retry-After": str(retry)})
        try:
            body = await request.json()
        except (ValueError, RecursionError):
            return Response(status_code=400)
        if not isinstance(body, dict) or body.get("confirm") is not True:
            return Response(status_code=422)
        action = body.get("action")
        password = body.get("password")
        if not isinstance(password, str) or len(password) > 128 or not isinstance(action, str):
            return Response(status_code=422)

        def current() -> bool:
            return key in self.sessions and self.sessions[key][1] > monotonic()

        if not current():
            return Response(status_code=401)
        try:
            if not await asyncio.to_thread(self.account.verify, self.account.username, password):
                return Response(status_code=403)
            if not current():
                return Response(status_code=401)
            if action == "password":
                new = body.get("newPassword")
                if (
                    not isinstance(new, str)
                    or not valid_password(new)
                    or new != body.get("repeat")
                    or new == password
                ):
                    return Response(status_code=422)
                salt = secrets.token_hex(16)
                verifier = await asyncio.to_thread(digest, new, salt)
                if not current():
                    return Response(status_code=401)
                state.database.put_secret(
                    self.credential, salt + ":" + verifier, utc_now().isoformat()
                )
                self.account = replace(self.account, salt=salt, verifier=verifier)
                self.sessions.clear()
                return JSONResponse({"signedOut": True})
            if action == "rotate" and state.startup.auth.mode == "token":
                return JSONResponse({"token": state.tokens.rotate()})
            if action == "reconnect" and isinstance(body.get("deviceId"), str):
                return JSONResponse(
                    state.service.start_connection_operation(body["deviceId"], "reconnect"),
                    status_code=202,
                )
            if action in ("bluetooth", "restart", "reboot") and await appliance.execute(
                action, state.startup.simulation.enabled
            ):
                return JSONResponse({"accepted": True}, status_code=202)
        except (StateConflictError, ResourceNotFoundError):
            return Response(status_code=409)
        except (OSError, TimeoutError, ValueError):
            return Response(status_code=503)
        return Response(status_code=409)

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
            if self.lock.locked():
                return Response(status_code=429)
            async with self.lock:
                return await self.login(request, peer.host)
        keys = headers.getlist(SESSION)
        if len(keys) != 1 or keys[0] not in self.sessions:
            return Response(status_code=401)
        address, expires = self.sessions[keys[0]]
        if address != peer.host or expires <= monotonic():
            return Response(status_code=401)
        if path == "/admin/control":
            if self.lock.locked():
                return Response(status_code=429)
            async with self.lock:
                return await self.control(request, keys[0])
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
