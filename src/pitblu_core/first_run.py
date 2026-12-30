"""Short-lived installer dialogue. Runs before sudo and never opens the database."""

import secrets
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from time import monotonic
from urllib.parse import parse_qs

from pitblu_core.api_client import ApiError
from pitblu_core.terminal import Terminal

PAGE = b"""<!doctype html><html lang="en-GB"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Set up PitBlu Core</title>
<style>body{background:#f5f8fb;color:#172e48;font:17px/1.6 system-ui;
max-width:32rem;margin:6vh auto;padding:1rem}input,button{font:inherit;padding:.5rem;
max-width:90%}button{background:#064b98;color:white;border:0;border-radius:.5rem}</style>
<img src="/logo" width="150" alt="PitBlu"><h1>Set up Core</h1>
<form method="post" action="/" autocomplete="off">
<label>One-time code from the installer<br>
<input name="code" type="password" required maxlength="32" autocomplete="off"></label>
<p><label><input type="radio" name="mode" required value="token"> TOKEN (recommended)</label>
<br>Keep the administrator token shown in the terminal.</p>
<p><label><input type="radio" name="mode" required value="none"> NONE (loopback only)</label>
<br>Every local user and program gets administrator access. Use only on a private Pi.
Never forward a NONE console.</p>
<button>Continue installation</button></form></html>"""


def show_tunnel(terminal: Terminal, endpoint: str) -> None:
    """Keep the browser's Host and Origin identical at both ends of SSH."""
    terminal.write(
        "From a trusted computer, use a second terminal. Replace USER@PI with your "
        "usual SSH destination and use the same SSH options."
    )
    terminal.write(f"ssh -N -o ExitOnForwardFailure=yes -L {endpoint}:{endpoint} USER@PI")
    terminal.write(
        "Only open the address above once SSH connects. If forwarding fails, stop. "
        "Press Ctrl+C in the second terminal when finished."
    )


def choose_mode(terminal: Terminal) -> str:
    if not terminal.output_stream.isatty():
        raise ApiError("Use a private interactive terminal for setup.")
    code = secrets.token_urlsafe(24)
    deadline = monotonic() + 600
    selected = ""
    attempts = 0

    class Handler(BaseHTTPRequestHandler):
        timeout = 3

        def log_message(self, format: str, *args: object) -> None:
            pass

        def reply(self, status: int, body: bytes, mime: str = "text/plain") -> None:
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Cache-Control", "no-store")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; "
                "frame-ancestors 'none'; form-action 'self'; base-uri 'none'",
            )
            self.send_header("Cross-Origin-Opener-Policy", "same-origin")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def local(self) -> bool:
            return (
                self.client_address[0] == "127.0.0.1"
                and self.headers.get_all("Host") == [host]
                and not any(
                    k in self.headers for k in ("Forwarded", "X-Forwarded-For", "X-Forwarded-Host")
                )
                and monotonic() < deadline
            )

        def do_GET(self) -> None:
            if not self.local() or self.headers.get_all("Sec-Fetch-Site") not in (
                None,
                ["none"],
                ["same-origin"],
            ):
                self.reply(403, b"Open the address directly.")
            elif self.path == "/":
                self.reply(200, PAGE, "text/html")
            elif self.path == "/logo":
                self.reply(
                    200,
                    (Path(__file__).parent / "web/pitblu-header-logo.png").read_bytes(),
                    "image/png",
                )
            else:
                self.reply(404, b"Unknown page")

        def do_POST(self) -> None:
            nonlocal selected, attempts
            size = self.headers.get("Content-Length", "")
            if (
                not self.local()
                or self.path != "/"
                or selected
                or self.headers.get_all("Origin") != ["http://" + host]
                or self.headers.get_all("Sec-Fetch-Site") != ["same-origin"]
                or self.headers.get_all("Content-Type") != ["application/x-www-form-urlencoded"]
                or "Transfer-Encoding" in self.headers
                or self.headers.get_all("Content-Length") != [size]
                or not size.isascii()
                or not size.isdecimal()
                or len(size) > 3
                or int(size) > 128
            ):
                self.reply(403, b"Use the installer page.")
                return
            attempts += 1
            raw = self.rfile.read(int(size))
            try:
                fields = parse_qs(raw.decode("ascii"), strict_parsing=True, max_num_fields=2)
            except ValueError:
                fields = {}
            if (
                len(raw) != int(size)
                or fields.get("mode") not in (["token"], ["none"])
                or not secrets.compare_digest(fields.get("code", [""])[0].encode(), code.encode())
                or monotonic() >= deadline
            ):
                self.reply(403, b"Invalid or expired code. Check the installer.")
                return
            selected = fields["mode"][0]
            self.reply(200, b"Return to the installer to finish. Close this tab.")

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        host = f"127.0.0.1:{server.server_port}"
        terminal.write(f"Setup address: http://{host}/")
        terminal.write(f"One-time setup code (10 minutes): {code}")
        terminal.write("On the Pi, open the address directly. For headless setup choose TOKEN.")
        show_tunnel(terminal, host)
        server.timeout = 1
        while not selected and attempts < 5 and monotonic() < deadline:
            server.handle_request()
    if not selected:
        raise ApiError("Setup expired or too many attempts. Run install again.")
    terminal.write("Close the setup tab and stop any setup tunnel now.")
    return selected
