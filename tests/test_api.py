import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast

from fastapi import FastAPI
from fastapi.testclient import TestClient

from pitblu_core.adapters.simulated import SimulatedIGrillAdapter
from pitblu_core.api import create_app
from pitblu_core.auth import AdministratorTokens
from pitblu_core.configuration import ConfigurationManager
from pitblu_core.deployment import startup_configuration
from pitblu_core.models import utc_now
from pitblu_core.storage import AdministrativeStore


def client(*, authentication: bool = False) -> tuple[TestClient, AdministrativeStore]:
    store = AdministrativeStore()
    environment = {"PITBLU_AUTH__MODE": "token"} if authentication else {}
    with TemporaryDirectory() as directory:
        path = Path(directory) / "config.yaml"
        path.write_text("auth:\n  mode: none\n")
        config = ConfigurationManager(
            store, environ=environment, yaml_path=None if authentication else path
        )
    if authentication:
        token = AdministratorTokens(store).bootstrap()
    app = create_app(
        adapter=SimulatedIGrillAdapter(4, clock=utc_now),
        store=store,
        configuration=config,
    )
    if authentication:
        app.state.test_token = token
    return TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 1234)), store


def completed_operation(api: TestClient, operation_id: str) -> dict[str, Any]:
    for _ in range(50):
        operation = cast("dict[str, Any]", api.get(f"/api/v1/operations/{operation_id}").json())
        if operation["status"] in {"succeeded", "failed"}:
            return operation
    raise AssertionError("operation did not complete")


def test_device_and_operation_contract() -> None:
    api, store = client()
    with api:
        assert api.get("/health").json() == {"status": "ok"}
        assert api.get("/ready").status_code == 200
        assert api.get("/api/v1/diagnostics").json()["mqtt"]["state"] == "disabled"
        assert api.get("/api/v1/events/operations").json() == []
        assert api.get("/api/v1/bluetooth").json()["source"] == "simulated"

        scan = api.post("/api/v1/scans", json={}).json()
        assert scan["status"] in {"queued", "running", "succeeded"}
        assert completed_operation(api, scan["operationId"])["status"] == "succeeded"
        scan_result = api.get(f"/api/v1/scans/{scan['operationId']}").json()
        discovered = scan_result["devices"][0]
        assert "address" not in str(discovered).lower()

        created = api.post(
            "/api/v1/devices",
            json={"discoveryId": discovered["discoveryId"], "connect": True},
        )
        assert created.status_code == 201
        device_id = created.json()["device"]["deviceId"]
        assert created.json()["device"]["desiredState"] == "connected"
        connection = created.json()["operation"]
        assert completed_operation(api, connection["operationId"])["status"] == "succeeded"
        heartbeat = api.get(f"/api/v1/devices/{device_id}").json()["heartbeat"]
        assert heartbeat["status"] == "healthy"
        assert heartbeat["fresh"] is True
        assert heartbeat["source"] == "simulated"
        assert heartbeat["lastSuccessfulCommunicationAt"]
        assert heartbeat["sessionId"] == api.get("/api/v1/status").json()["sessionId"]
        assert len(api.get(f"/api/v1/devices/{device_id}/probes").json()) == 4
        assert api.get(f"/api/v1/devices/{device_id}/battery").json()["percentage"] == 100

        patched = api.patch(
            f"/api/v1/devices/{device_id}",
            json={"friendlyName": "Patio thermometer", "automaticReconnection": False},
        ).json()
        assert patched["friendlyName"] == "Patio thermometer"
        assert not patched["automaticReconnection"]

        reconnect = api.post(f"/api/v1/devices/{device_id}/reconnect")
        assert completed_operation(api, reconnect.json()["operationId"])["status"] == "succeeded"
        first = api.post(f"/api/v1/devices/{device_id}/disconnect")
        second = api.post(f"/api/v1/devices/{device_id}/disconnect")
        assert first.status_code == second.status_code == 202
        assert api.get("/api/v1/operations").json()
        assert api.get(f"/api/v1/operations/{first.json()['operationId']}").status_code == 200
        events = api.get("/api/v1/events").json()
        assert events
        assert {event["source"] for event in events} == {"simulated"}
        assert api.get("/api/v1/events/operations").json()
        assert "probe.temperature" in {event["type"] for event in events}
        assert "thermometer.heartbeat" in {event["type"] for event in events}
        assert all(
            event["deviceId"] == device_id
            for event in events
            if event["type"].startswith(("device.", "probe."))
        )
        assert api.delete(f"/api/v1/devices/{device_id}").status_code == 204
    store.close()


def test_authentication_rotation_and_safe_errors() -> None:
    api, store = client(authentication=True)
    token: str = cast(FastAPI, api.app).state.test_token
    headers = {"Authorization": f"Bearer {token}"}
    with api:
        assert api.get("/health").status_code == 200
        unauthorised = api.get("/ready")
        assert unauthorised.status_code == 401
        assert unauthorised.json()["error"]["code"] == "authentication_required"
        assert "x-correlation-id" in unauthorised.headers
        assert api.get("/ready", headers=headers).status_code == 200
        assert api.get("/api/v1/diagnostics").status_code == 401
        assert api.get("/api/v1/events/operations").status_code == 401

        rotation = api.post("/api/v1/auth/token/rotate", headers=headers)
        replacement = rotation.json()["token"]
        assert token not in str(store.auth_record())
        assert api.get("/ready", headers=headers).status_code == 401
        headers = {"Authorization": f"Bearer {replacement}"}
        assert api.get("/ready", headers=headers).status_code == 200

        missing = api.get("/api/v1/devices/not-found", headers=headers)
        assert missing.status_code == 404
        assert missing.json()["error"]["correlationId"]
    store.close()


def test_documentation_routes_require_configured_authentication() -> None:
    api, store = client(authentication=True)
    token: str = cast(FastAPI, api.app).state.test_token
    with api:
        for path in ("/openapi.json", "/docs", "/redoc"):
            assert api.get(path).status_code == 401
            assert api.get(path, headers={"Authorization": "Bearer " + token}).status_code == 200
    store.close()


def test_configuration_concurrency_validation_and_secret_redaction() -> None:
    api, store = client()
    with api:
        response = api.get("/api/v1/config")
        assert response.headers["etag"] == '"1"'
        assert response.json()["settings"]["server.port"]["value"] == 8080
        assert response.json()["secrets"]["mqtt.password"]["configured"] is False
        assert api.post(
            "/api/v1/config/validate", json={"values": {"server.port": 8081}}
        ).json() == {"valid": True}

        missing_precondition = api.patch("/api/v1/config", json={"values": {"server.port": 8081}})
        assert missing_precondition.status_code == 409
        updated = api.patch(
            "/api/v1/config",
            headers={"If-Match": '"1"'},
            json={"values": {"server.port": 8081}},
        )
        assert updated.status_code == 200
        assert updated.headers["etag"] == '"2"'
        assert (
            api.patch(
                "/api/v1/config",
                headers={"If-Match": '"1"'},
                json={"values": {"server.port": 8082}},
            ).status_code
            == 409
        )

        secret_value = "must-never-be-returned"
        secret = api.put("/api/v1/config/secrets/mqtt.password", json={"value": secret_value})
        assert secret.status_code == 200
        assert secret_value not in secret.text
        assert api.get("/api/v1/config").json()["secrets"]["mqtt.password"]["configured"]
        assert api.delete("/api/v1/config/secrets/mqtt.password").json()["configured"] is False

        invalid: dict[str, Any] = {"values": {"server.port": 70000}}
        assert api.post("/api/v1/config/validate", json=invalid).status_code == 422

        echoed_secret = "x" * 4097
        rejected = api.put("/api/v1/config/secrets/mqtt.password", json={"value": echoed_secret})
        assert rejected.status_code == 422
        assert echoed_secret not in rejected.text
    store.close()


def test_managed_api_rejects_disabling_authentication_and_remains_startable(
    tmp_path: Path,
) -> None:
    database = tmp_path / "managed.sqlite3"
    store = AdministrativeStore(database)
    token = AdministratorTokens(store).bootstrap()
    environment = {"PITBLU_MANAGED": "true", "PITBLU_AUTH__MODE": "token"}
    configuration = startup_configuration(store, environment)
    configuration.update({"server.port": 8091}, expected_version=configuration.version)
    state = store.config_state()
    headers = {"Authorization": f"Bearer {token}"}
    app = create_app(adapter=SimulatedIGrillAdapter(), store=store, configuration=configuration)
    try:
        with TestClient(app, headers=headers) as api:
            before = api.get("/api/v1/config")
            assert before.status_code == 200
            mode = before.json()["settings"]["auth.mode"]
            assert mode["allowed"] == ["token"]
            assert mode["editable"] is False
            assert mode["value"] == "token"
            assert api.get("/api/v1/config/schema").json()["settings"]["auth.mode"] == mode

            payload = {"values": {"auth.mode": "disabled", "server.port": 8092}}
            version = before.headers["etag"]
            for rejected in (
                api.post("/api/v1/config/validate", json=payload),
                api.patch("/api/v1/config", headers={"If-Match": version}, json=payload),
            ):
                assert rejected.status_code == 422
                assert rejected.json()["error"]["code"] == "validation_error"
                assert "change authentication only in local YAML" in rejected.text
            after = api.get("/api/v1/config")
            assert after.headers["etag"] == version
            assert after.json() == before.json()
            assert store.config_state() == state
    finally:
        store.close()

    reopened = AdministrativeStore(database)
    try:
        startup = startup_configuration(reopened, environment)
        assert startup.config.auth.mode == "token"
        assert startup.config.server.bind == "127.0.0.1"
        assert startup.config.server.port == 8091
        assert reopened.config_state() == state
    finally:
        reopened.close()


def test_configuration_patch_returns_and_persists_canonical_values() -> None:
    environment = {"PITBLU_MQTT__HOST": "broker.local", "PITBLU_MQTT__ENABLED": "true"}
    store = AdministrativeStore()
    configuration = ConfigurationManager(store, environ=environment)
    token = AdministratorTokens(store).bootstrap()
    configuration.update({"mqtt.enabled": False}, expected_version=1)
    app = create_app(adapter=SimulatedIGrillAdapter(), store=store, configuration=configuration)
    values = {"mqtt.enabled": "false", "mqtt.port": "1884", "polling.probe_interval": "7.5"}
    expected = {"mqtt.enabled": False, "mqtt.port": 1884, "polling.probe_interval": 7.5}
    try:
        with TestClient(app, headers={"Authorization": "Bearer " + token}) as api:
            path = "/api/v1/config"
            before = api.get(path)
            result = api.post(f"{path}/validate", json={"values": values})
            assert result.json() == {"valid": True}
            assert api.get(path).headers["etag"] == before.headers["etag"]

            updated = api.patch(
                path, headers={"If-Match": before.headers["etag"]}, json={"values": values}
            )
            assert updated.status_code == 200
            settings = api.get(path).json()["settings"]
            assert settings == updated.json()["settings"]
            for key, value in expected.items():
                assert settings[key]["value"] == value
                assert type(settings[key]["value"]) is type(value)
                assert settings[key]["type"] == type(value).__name__
                assert settings[key]["source"] == "persisted_override"
            assert settings["mqtt.host"]["source"] == "environment"
            assert settings["mqtt.host"]["value"] == "broker.local"
            assert {key: json.loads(value) for key, value in store.config_state()[1].items()} == (
                expected
            )

        reloaded = ConfigurationManager(store, environ=environment)
        assert reloaded.describe()["settings"] == settings
        assert reloaded.config.mqtt.enabled is False
        assert reloaded.config.mqtt.port == 1884
        assert reloaded.config.polling.probe_interval == 7.5
    finally:
        store.close()


def test_openapi_contains_the_v03_contract() -> None:
    api, store = client()
    paths = api.get("/openapi.json").json()["paths"]
    expected = {
        "/health",
        "/ready",
        "/api/v1/status",
        "/api/v1/bluetooth",
        "/api/v1/scans",
        "/api/v1/scans/{scan_id}",
        "/api/v1/devices",
        "/api/v1/devices/{device_id}",
        "/api/v1/devices/{device_id}/{action}",
        "/api/v1/devices/{device_id}/probes",
        "/api/v1/devices/{device_id}/battery",
        "/api/v1/operations",
        "/api/v1/operations/{operation_id}",
        "/api/v1/events",
        "/api/v1/events/stream",
        "/api/v1/config",
        "/api/v1/config/schema",
        "/api/v1/config/validate",
        "/api/v1/config/secrets/{secret_name}",
        "/api/v1/auth/token/rotate",
    }
    assert expected <= set(paths)
    store.close()


def test_partial_device_patch_preserves_omitted_name_and_allows_explicit_clear() -> None:
    api, store = client()
    with api:
        scan = api.post("/api/v1/scans", json={}).json()
        completed_operation(api, scan["operationId"])
        discovered = api.get(f"/api/v1/scans/{scan['operationId']}").json()["devices"][0]
        device = api.post(
            "/api/v1/devices",
            json={"discoveryId": discovered["discoveryId"], "friendlyName": "Garden"},
        ).json()
        path = f"/api/v1/devices/{device['deviceId']}"
        for patch in (
            {},
            {"automaticReconnection": False},
            {"discoveryId": discovered["discoveryId"]},
        ):
            response = api.patch(path, json=patch)
            assert response.status_code == 200
            assert response.json()["friendlyName"] == "Garden"
        assert api.get(path).json()["automaticReconnection"] is False
        assert api.patch(path, json={"friendlyName": None}).json()["friendlyName"] is None
        assert api.patch(path, json={"friendlyName": "Patio"}).json()["friendlyName"] == "Patio"
        assert api.get(path).json()["friendlyName"] == "Patio"
        assert api.patch("/api/v1/devices/missing", json={}).status_code == 404
    store.close()


def test_cors_allows_config_version_headers_without_bypassing_authentication() -> None:
    store = AdministrativeStore()
    token = AdministratorTokens(store).bootstrap()
    origin = "https://frontend.example"
    configuration = ConfigurationManager(
        store,
        environ={
            "PITBLU_AUTH__MODE": "token",
            "PITBLU_SERVER__CORS_ORIGINS": '["https://frontend.example"]',
        },
    )
    app = create_app(store=store, configuration=configuration)
    with TestClient(app) as api:
        preflight = api.options(
            "/api/v1/config",
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": "PATCH",
                "Access-Control-Request-Headers": (
                    "authorization,content-type,if-match,x-correlation-id"
                ),
            },
        )
        assert preflight.status_code == 200
        assert preflight.headers["access-control-allow-origin"] == origin
        assert api.get("/api/v1/config", headers={"Origin": origin}).status_code == 401
        headers = {"Origin": origin, "Authorization": "Bearer " + token}
        response = api.get("/api/v1/config", headers=headers)
        assert response.status_code == 200
        exposed = {
            item.strip().lower()
            for item in response.headers["access-control-expose-headers"].split(",")
        }
        assert {"etag", "x-correlation-id"} <= exposed
        updated = api.patch(
            "/api/v1/config",
            headers=headers
            | {"If-Match": response.headers["etag"], "X-Correlation-ID": "config-editor-test"},
            json={"values": {"polling.probe_interval": 6}},
        )
        assert updated.status_code == 200
        assert updated.headers["etag"] != response.headers["etag"]
        assert updated.headers["x-correlation-id"] == "config-editor-test"
        denied = api.options(
            "/api/v1/config",
            headers={
                "Origin": "https://untrusted.example",
                "Access-Control-Request-Method": "PATCH",
            },
        )
        assert denied.status_code == 400
        assert "access-control-allow-origin" not in denied.headers
    store.close()
