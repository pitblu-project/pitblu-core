import io
import socket
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPResponse
from queue import Queue

import pytest

from pitblu_core import first_run
from pitblu_core.api_client import ApiError
from pitblu_core.terminal import Terminal


class Screen(io.StringIO):
    def isatty(self) -> bool:
        return True


class SetupTerminal(Terminal):
    def __init__(self) -> None:
        super().__init__(output_stream=Screen())
        self.lines: Queue[str] = Queue()

    def write(self, message: object = "") -> None:
        self.lines.put(str(message))


@pytest.mark.parametrize("mode", ["token", "none", "invalid", "expired"])
def test_choice(mode: str, monkeypatch: pytest.MonkeyPatch) -> None:
    terminal = SetupTerminal()
    now = 0.0
    monkeypatch.setattr(first_run, "monotonic", lambda: now)
    with ThreadPoolExecutor(1) as pool:
        result = pool.submit(first_run.choose_mode, terminal)
        host = terminal.lines.get(timeout=3).split("//")[1].rstrip("/")
        code = terminal.lines.get(timeout=3).split()[-1]
        origin = "http://" + host

        def post(choice: str, secret: str, site: str = origin, target: str = host) -> int:
            # Send headers and body together. On Windows a second send can race
            # the server closing a request rejected at the header checks.
            address, port = host.split(":")
            body = f"mode={choice}&code={secret}"
            request = (
                f"POST / HTTP/1.1\r\nHost: {target}\r\nOrigin: {site}\r\n"
                "Sec-Fetch-Site: same-origin\r\n"
                "Content-Type: application/x-www-form-urlencoded\r\n"
                f"Content-Length: {len(body)}\r\n\r\n{body}"
            )
            with socket.create_connection((address, int(port)), timeout=3) as conn:
                conn.sendall(request.encode("ascii"))
                with HTTPResponse(conn) as response:
                    response.begin()
                    response.read()
                    return response.status

        try:
            assert "headless setup" in terminal.lines.get(timeout=3)
            assert "second terminal" in terminal.lines.get(timeout=3)
            assert terminal.lines.get(timeout=3) == (
                f"ssh -N -o ExitOnForwardFailure=yes -L {host}:{host} USER@PI"
            )
            assert post("none", code, "http://127.0.0.1:1") == 403
            assert post("none", code, target="127.0.0.1:1") == 403
            assert post("none", code, "null") == 403
            assert post("none", code, target="example.org") == 403
            assert post("none", "wrong") == 403
            assert post("other", code) == 403
            if mode == "expired":
                now = 601
                with pytest.raises(ApiError):
                    result.result(timeout=3)
            elif mode == "invalid":
                for _ in range(3):
                    assert post("token", "wrong") == 403
                with pytest.raises(ApiError):
                    result.result(timeout=3)
            else:
                assert post(mode, code) == 200
                assert result.result(timeout=3) == mode
                with pytest.raises(OSError):
                    post("none", code)
        finally:
            now = 601


def test_redirected_output() -> None:
    with pytest.raises(ApiError):
        first_run.choose_mode(Terminal(output_stream=io.StringIO()))


def test_ipv6_tunnel_uses_brackets_and_preserves_port() -> None:
    screen = Screen()
    first_run.show_tunnel(Terminal(output_stream=screen), "[::1]:8123")
    assert "-L [::1]:8123:[::1]:8123 USER@PI" in screen.getvalue()
