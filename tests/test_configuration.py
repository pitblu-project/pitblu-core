import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from pitblu_core.configuration import ConfigurationManager
from pitblu_core.storage import AdministrativeStore, VersionConflictError


def test_configuration_layers_and_metadata(tmp_path: Path) -> None:
    yaml_path = tmp_path / "config.yaml"
    yaml_path.write_text("bluetooth:\n  scan_duration: 7\n", encoding="utf-8")
    store = AdministrativeStore()
    manager = ConfigurationManager(
        store, yaml_path=yaml_path, environ={"PITBLU_MQTT__ENABLED": "true"}
    )
    description = manager.describe()
    assert description["settings"]["bluetooth.scan_duration"]["source"] == "yaml"
    assert description["settings"]["mqtt.enabled"]["value"] is True
    assert description["settings"]["server.port"]["default"] == 8080
    assert description["settings"]["bluetooth.connect_timeout"]["default"] == 20

    manager.update({"bluetooth.scan_duration": 8}, expected_version=1)
    assert manager.version == 2
    assert manager.describe()["settings"]["bluetooth.scan_duration"]["source"] == (
        "persisted_override"
    )
    with pytest.raises(VersionConflictError):
        manager.update({}, expected_version=1)
    store.close()


def test_configuration_validation_is_whole_and_secure(tmp_path: Path) -> None:
    store = AdministrativeStore()
    path = tmp_path / "config.yaml"
    path.write_text("auth: {mode: none}")
    manager = ConfigurationManager(store, yaml_path=path, environ={})
    with pytest.raises(ValidationError, match="token authentication"):
        manager.validate_patch({"server.bind": "0.0.0.0"})
    accepted = ConfigurationManager(store, environ={}).validate_patch(
        {"server.bind": "0.0.0.0", "server.port": 8081}
    )
    assert accepted.server.port == 8081
    with pytest.raises(ValueError, match="unknown"):
        manager.validate_patch({"unknown": True})
    assert manager.version == 1
    store.close()


def test_persisted_overrides_survive_manager_recreation() -> None:
    store = AdministrativeStore()
    manager = ConfigurationManager(store, environ={})
    manager.update({"simulation.enabled": True}, 1)
    recreated = ConfigurationManager(store, environ={})
    assert recreated.config.simulation.enabled
    assert json.loads(store.config_state()[1]["simulation.enabled"]) is True
    store.close()


def test_legacy_overrides_and_startup_layers_are_normalised_without_losing_sources(
    tmp_path: Path,
) -> None:
    yaml_path = tmp_path / "config.yaml"
    yaml_path.write_text('server:\n  port: "8091"\nmqtt:\n  tls: "false"\n', encoding="utf-8")
    environment = {"PITBLU_SERVER__PORT": '"8092"', "PITBLU_MQTT__ENABLED": "true"}
    store = AdministrativeStore()
    try:
        version = store.replace_config({"mqtt.enabled": '"false"'}, expected_version=1)
        manager = ConfigurationManager(store, yaml_path=yaml_path, environ=environment)
        settings = manager.describe()["settings"]
        assert settings["server.port"]["value"] == 8092
        assert settings["server.port"]["source"] == "environment"
        assert settings["mqtt.tls"]["value"] is False
        assert settings["mqtt.tls"]["source"] == "yaml"
        assert settings["mqtt.enabled"]["value"] is False
        assert settings["mqtt.enabled"]["source"] == "persisted_override"
        assert store.config_state() == (version, {"mqtt.enabled": '"false"'})

        manager.update({"mqtt.port": "1884"}, expected_version=version)
        assert store.config_state() == (version + 1, {"mqtt.enabled": "false", "mqtt.port": "1884"})
    finally:
        store.close()
