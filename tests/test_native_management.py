"""Run the native deployment script on Linux with isolated paths and no privileges."""

import os
import shutil
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from pitblu_core.auth import AdministratorTokens
from pitblu_core.deployment import startup_configuration
from pitblu_core.storage import AdministrativeStore

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux native deployment harness")

# Bash functions replace account management, service activation and package installation.
# The script still drives real pitblu-state, install, SQLite, file modes and symlink swaps.
_STUBS = r"""
id() {
    if [[ $# == 1 ]]; then echo 0; else echo 1001; fi
}
getent() { echo "fixture:$state:/usr/sbin/nologin"; }
useradd() { return 1; }
usermod() { :; }
bluetoothctl() { return 1; }
systemctl() { echo "$*" >> "$ROOT/service-calls"; }
runuser() { shift 3; "$@"; }
install() {
    local args=()
    while (($#)); do
        case "$1" in
            -o|-g) shift 2 ;;
            *) args+=("$1"); shift ;;
        esac
    done
    command install "${args[@]}"
}
python3() {
    [[ "$1 $2" == "-m venv" ]] || return 1
    local bin="$3/bin"
    mkdir -p "$bin"
    cp "$ROOT/python" "$bin/python"
    cp "$ROOT/state" "$bin/pitblu-state"
    for tool in pitblu-api pitblu-core-config pitblu-core-install; do
        cp /bin/true "$bin/$tool"
    done
}
systemd-run() {
    while [[ "$1" == --* ]]; do
        case "$1" in
            --setenv=*) export "${1#--setenv=}" ;;
        esac
        shift
    done
    [[ "$PITBLU_MANAGED" == true && "$PITBLU_CONFIG_FILE" == "$ROOT/etc/pitblu-core/config.yaml" ]]
    [[ "$PITBLU_DATABASE_PATH" == "$ROOT/var/lib/pitblu-core/state.sqlite3" ]]
    "$@"
}
"""


class Native:
    def __init__(self, root: Path) -> None:
        self.root = root
        source = Path(__file__).resolve().parents[1]
        shutil.copytree(source / "deploy", root / "deploy")
        shutil.copyfile(source / "pyproject.toml", root / "pyproject.toml")
        for folder in [
            "root",
            "run/lock",
            "etc/systemd/system",
            "etc/polkit-1/rules.d",
            "usr/local/bin",
        ]:
            (root / folder).mkdir(parents=True)
        self.script = root / "deploy/manage.sh"
        script = self.script.read_text()
        for prefix in ["/opt/", "/etc/", "/var/", "/usr/local/", "/run/lock/", "/root/"]:
            assert prefix in script
            script = script.replace(prefix, str(root) + prefix)
        self.script.write_text(script)
        (root / "stubs").write_text(_STUBS)
        (root / "python").write_text(
            '#!/bin/bash\nif [[ "$1 $2" == "-m pip" ]]; then exit 0; fi\nexec "$PY" "$@"\n'
        )
        (root / "state").write_text(
            '#!/bin/bash\nif [[ "$1" == provision && "$INTERRUPT" == yes ]]; then exit 73; fi\n'
            'exec "$STATE_TOOL" "$@"\n'
        )
        for name in ["python", "state"]:
            (root / name).chmod(0o755)
        self.database = root / "var/lib/pitblu-core/state.sqlite3"
        self.config = root / "etc/pitblu-core/config.yaml"
        self.secret = root / "root/pitblu-core-initial-token"
        self.current = root / "opt/pitblu-core/current"
        self.calls = root / "service-calls"
        self.backups = root / "var/backups/pitblu-core"

    def run(self, *args: str, interrupt: bool = False, success: bool = True) -> str:
        state_tool = shutil.which("pitblu-state")
        assert state_tool is not None
        result = subprocess.run(
            ["bash", str(self.script), *args],
            cwd=self.root,
            env={
                "PATH": os.environ["PATH"],
                "ROOT": str(self.root),
                "PY": sys.executable,
                "BASH_ENV": str(self.root / "stubs"),
                "STATE_TOOL": state_tool,
                "INTERRUPT": "yes" if interrupt else "no",
            },
            text=True,
            capture_output=True,
            timeout=40,
            check=False,
        )
        assert (result.returncode == 0) == success, result.stderr
        return result.stdout + result.stderr


@pytest.mark.parametrize("choice", [(), ("token",), ("none",)])
def test_native_install_upgrade_restore(tmp_path: Path, choice: tuple[str, ...]) -> None:
    native = Native(tmp_path)
    output = native.run("install", *choice)
    policy = tmp_path / "etc/polkit-1/rules.d/49-pitblu-core.rules"
    assert policy.read_bytes() == (native.current / "49-pitblu-core.rules").read_bytes()
    assert 'subject.system_unit !== "pitblu-core.service"' in policy.read_text()
    assert 'action.lookup("verb") === "restart"' in policy.read_text()
    first = native.current.resolve(strict=True)
    local = choice == ("none",)
    original = native.config.read_text()
    assert ("mode: none" if local else "mode: token") in original
    assert "bind: 127.0.0.1" in original
    assert "simulation:\n  enabled: false" in original
    assert native.config.stat().st_mode & 0o777 == 0o640
    assert (first / "api-port").read_text().strip() == "8080"
    assert native.secret.exists() != local
    with closing(AdministrativeStore(native.database)) as store:
        assert AdministratorTokens(store).status().configured != local
        if not local:
            assert native.secret.stat().st_mode & 0o777 == 0o600
            credential = native.secret.read_text().strip()
            assert credential not in output
            assert AdministratorTokens(store).verify(credential)
        store.put_secret("mqtt.password", "fixture", "fixture")
        store.save_device(
            dict(
                device_id="fixture",
                discovery_id="selection",
                name="sample",
                friendly_name=None,
                model="igrill-v202",
                auto_reconnect=True,
                desired_state="connected",
                observed_state="disconnected",
                created_at="fixture",
            )
        )
        record = store.auth_record()
    web = native.config.with_name("console.json")
    web.write_text("protected-console-fixture")
    web.chmod(0o640)
    native.run("backup")
    (backup,) = native.backups.iterdir()
    assert backup.stat().st_mode & 0o777 == 0o700
    assert (backup / "state.sqlite3").stat().st_mode & 0o777 == 0o600
    native.config.write_text("auth: {mode: none}\nserver: {bind: '::1', port: 8091}")
    native.run("upgrade")
    second = native.current.resolve(strict=True)
    assert web.read_text() == "protected-console-fixture"
    assert web.stat().st_mode & 0o777 == 0o640
    assert (backup / "config/console.json").read_text() == web.read_text()
    assert first != second
    assert (second / "api-family").read_text().strip() == "6"
    with closing(AdministrativeStore(native.database)) as store:
        assert store.device("fixture") is not None and store.auth_record() == record
        store.delete_device("fixture")
        store.delete_secret("mqtt.password")
    native.config.write_text("auth: {mode: token}")
    if local:
        previous = native.calls.read_text()
        assert "bootstrap" in native.run("upgrade", success=False)
        assert native.calls.read_text() == previous + "stop pitblu-core.service\n"
        assert native.current.resolve() == second
    else:
        native.run("upgrade")
        with closing(AdministrativeStore(native.database)) as store:
            assert store.auth_record() == record
    native.run("rollback", str(backup))
    assert native.current.resolve() == first
    assert native.config.read_text() == original
    assert native.calls.read_text().endswith("daemon-reload\nstart pitblu-core.service\n")
    with closing(AdministrativeStore(native.database)) as store:
        assert store.device("fixture") is not None
        assert store.get_secret("mqtt.password") == "fixture"
        assert store.auth_record() == record


def test_interrupted_native_provisioning(tmp_path: Path) -> None:
    native = Native(tmp_path)
    native.run("install", interrupt=True, success=False)
    assert not native.current.is_symlink() and not native.calls.exists()
    assert not native.secret.exists()
    assert "mode: token" in native.config.read_text()
    assert "Existing deployment" in native.run("install", "none", success=False)
    assert "mode: token" in native.config.read_text()
    with closing(AdministrativeStore(native.database)) as store:
        assert store.auth_record() is None


@pytest.mark.parametrize("mode", ["token", "none"])
def test_native_simulator_install_and_upgrade(tmp_path: Path, mode: str) -> None:
    native = Native(tmp_path)
    assert "Simulator selected" in native.run("install", mode, "--simulate")
    original = native.config.read_bytes()
    assert native.secret.exists() == (mode == "token")
    for phase in ("fresh", "upgrade"):
        if phase == "upgrade":
            assert "Synthetic readings" in native.run("guided-upgrade")
        assert native.config.read_bytes() == original
        assert native.config.stat().st_mode & 0o777 == 0o640
        with closing(AdministrativeStore(native.database)) as store:
            config = startup_configuration(
                store, {"PITBLU_CONFIG_FILE": str(native.config), "PITBLU_MANAGED": "true"}
            ).config
            assert config.simulation.enabled
            assert config.auth.mode == mode
            assert config.server.bind == "127.0.0.1" and config.server.port == 8080
            assert not config.mqtt.enabled
            if mode == "token":
                assert AdministratorTokens(store).verify(native.secret.read_text().strip())


@pytest.mark.parametrize(
    "bad", ["missing", "invalid", "ambiguous", "unsafe", "missing-env", "denied"]
)
def test_guided_upgrade_fails_before_stop(tmp_path: Path, bad: str) -> None:
    native = Native(tmp_path)
    native.run("install", "token", "--simulate")
    before = native.calls.read_text()
    release = native.current.resolve()
    if bad == "denied":
        with (tmp_path / "stubs").open("a") as stub:
            stub.write("\nsystemd-run() { return 1; }\n")
    elif bad == "missing":
        native.config.unlink()
    elif bad == "missing-env":
        native.config.with_name("environment").unlink()
    else:
        native.config.write_text(
            {
                "invalid": "simulation: {enabled: invalid-private-value}",
                "ambiguous": "simulation: {enabled: true, enabled: false}",
                "unsafe": "auth: {mode: none}\nserver: {bind: '0.0.0.0'}",
            }[bad]
        )
    assert "invalid-private-value" not in native.run("guided-upgrade", success=False)
    assert native.calls.read_text() == before
    assert native.current.resolve() == release


def test_refuse_orphan_console(tmp_path: Path) -> None:
    native = Native(tmp_path)
    native.config.parent.mkdir(parents=True, exist_ok=True)
    existing = native.config.with_name("console.json")
    existing.write_text("existing")
    assert "Existing configuration" in native.run("install", "token", "--simulate", success=False)
    assert existing.read_text() == "existing"
    assert not native.current.exists()


def test_custom_policy_is_preserved(tmp_path: Path) -> None:
    native = Native(tmp_path)
    policy = tmp_path / "etc/polkit-1/rules.d/49-pitblu-core.rules"
    policy.write_text("unrelated policy")
    assert "Unrelated console rule" in native.run("install", success=False)
    assert not native.calls.exists()
    assert policy.read_text() == "unrelated policy"
