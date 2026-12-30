"""Keep Advanced Features aligned with the implemented public surface."""

import re
from pathlib import Path

from fastapi.routing import APIRoute

from pitblu_core.api import create_app
from pitblu_core.auth import AdministratorTokens
from pitblu_core.configuration import ConfigurationManager
from pitblu_core.events import EventType
from pitblu_core.storage import AdministrativeStore


def test_advanced_features_covers_routes_settings_and_events() -> None:
    guide = (Path(__file__).parents[1] / "docs" / "advanced-features.md").read_text(
        encoding="utf-8"
    )
    normalised = re.sub(r"\{[^{}\n]+\}", "{parameter}", guide)
    store = AdministrativeStore()
    try:
        configuration = ConfigurationManager(store, environ={})
        AdministratorTokens(store).bootstrap()
        app = create_app(store=store, configuration=configuration)
        for route in app.routes:
            if not isinstance(route, APIRoute):
                continue
            paths = (
                [
                    route.path.replace("{action}", action)
                    for action in ("connect", "disconnect", "reconnect")
                ]
                if "{action}" in route.path
                else [route.path]
            )
            for path in paths:
                # The sole secret route exposes mqtt.password, not arbitrary names.
                path = path.replace("{secret_name}", "mqtt.password")
                path = re.sub(r"\{[^{}]+\}", "{parameter}", path)
                for method in route.methods or set():
                    assert f"`{method} {path}`" in normalised
        for setting in configuration.describe()["settings"]:
            assert f"`{setting}`" in guide
        for event_type in EventType:
            assert f"| `{event_type.value}` |" in guide
        assert "| `B/v1/devices/{deviceId}/heartbeat` | Yes |" in guide
    finally:
        store.close()


def test_console_navigation_and_guide() -> None:
    root = Path(__file__).parents[1]
    page = (root / "src/pitblu_core/web/index.html").read_text(encoding="utf8")
    guide = (root / "docs/user-guide.md").read_text(encoding="utf8")
    assert re.findall(r'<section id="(.*?)"', page) == ["overview", "thermometers", "advanced"]
    for label in (
        "Overview",
        "Thermometers",
        "Advanced",
        "Reconnect to Weber® iGrill",
        "Enable Bluetooth On RaspberryPi®",
        "Restart pitblu-core services",
        "Reboot Raspberry Pi®",
        "Change administrator password",
        "Generate / rotate API token",
        "Scan for thermometers",
    ):
        assert label in page and label in guide
    assert 'href="https://github.com/pitblu-project/pitblu-core"' in page
    assert 'id="network"' not in page
