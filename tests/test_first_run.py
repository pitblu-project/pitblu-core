import io
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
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
            conn = HTTPConnection(host, timeout=3)
            conn.request(
                "POST",
                "/",
                f"mode={choice}&code={secret}",
                {
                    "Host": target,
                    "Origin": site,
                    "Sec-Fetch-Site": "same-origin",
                    "Content-Type": "application/x-www-form-urlencoded",
                },
            )
            response = conn.getresponse()
            response.read()
            conn.close()
            return response.status

        try:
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
