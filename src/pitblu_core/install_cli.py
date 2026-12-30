"""Guided, unprivileged installer for native pitblu-core deployments."""

from __future__ import annotations

import argparse
import os
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path

from pitblu_core.api_client import ApiClient, ApiError
from pitblu_core.first_run import NO_CONSOLE, private
from pitblu_core.system_checks import (
    CommandRunner,
    Dependency,
    bluetooth_check,
    dependency_checks,
    platform_checks,
    service_check,
    service_checks,
)
from pitblu_core.terminal import CheckResult, ResultLevel, Terminal

_EFFECTIVE_UID: Callable[[], int] | None = getattr(os, "geteuid", None)


def execute_foreground(arguments: Sequence[str]) -> int:
    """Run a fixed argument array with inherited terminal streams."""

    try:
        return subprocess.run(list(arguments), check=False).returncode
    except OSError:
        return 127


class InstallApplication:
    """Guide checks and delegate system changes to the reviewed deployment script."""

    def __init__(
        self,
        *,
        source_root: Path | None,
        terminal: Terminal | None = None,
        command_runner: CommandRunner | None = None,
        foreground: Callable[[Sequence[str]], int] = execute_foreground,
        deployment_root: Path = Path("/opt/pitblu-core"),
        unit_path: Path = Path("/etc/systemd/system/pitblu-core.service"),
        effective_uid: Callable[[], int] | None = _EFFECTIVE_UID,
    ) -> None:
        self.source_root = source_root
        self.terminal = terminal or Terminal()
        self._commands = command_runner or CommandRunner()
        self._foreground = foreground
        self._deployment_root = deployment_root
        self._unit_path = unit_path
        self._effective_uid = effective_uid

    @property
    def installed(self) -> bool:
        return (self._deployment_root / "current").exists() or self._unit_path.exists()

    def check(self, *, simulate: bool = False) -> int:
        self.terminal.heading("pitblu-core installation check")
        checks = platform_checks()
        dependencies, _missing = dependency_checks(self._commands)
        level = self.terminal.results(
            [*checks, *dependencies, bluetooth_check(self._commands, simulate=simulate)]
        )
        return 1 if level is ResultLevel.FAIL else 0

    def guided(self) -> int:
        if not self.terminal.interactive:
            self.terminal.write("Use pitblu-core-install check, install, or upgrade in a terminal.")
            return 2
        self.terminal.heading("pitblu-core guided installer")
        action = "upgrade" if self.installed else "install"
        self.terminal.write(
            "An existing deployment was found; upgrade is available."
            if self.installed
            else "No existing deployment was found; a fresh install is available."
        )
        if not self.terminal.confirm(f"Continue with {action}?"):
            return 0
        return self.deploy(action)

    def deploy(self, action: str, *, simulate: bool = False) -> int:
        if simulate and action != "install":
            raise ValueError("simulation selection requires a fresh install")
        if action not in {"install", "upgrade"}:
            raise ValueError("unsupported deployment action")
        if not self.terminal.interactive:
            self.terminal.result(
                CheckResult(ResultLevel.FAIL, "Installer", "installation requires a terminal")
            )
            return 1
        if self._effective_uid is not None and self._effective_uid() == 0:
            self.terminal.result(
                CheckResult(
                    ResultLevel.FAIL,
                    "Installer",
                    "run as your normal user; the installer requests sudo only when needed",
                )
            )
            return 1
        if (action == "install" and self.installed) or (action == "upgrade" and not self.installed):
            expected = "upgrade" if self.installed else "install"
            self.terminal.result(
                CheckResult(ResultLevel.FAIL, "Installer", f"use the {expected} command instead")
            )
            return 1
        if action == "install":
            self.terminal.write("  ___  _ _   ___ _")
            self.terminal.write(r" | _ \(_) |_| _ ) |_  _")
            self.terminal.write(r" |  _/ |  _| _ \ | || |")
            self.terminal.write(r" |_| |_|\__|___/_|\_,_|")
            self.terminal.write(" pitblu-core")
        script = self._deployment_script()
        checks = platform_checks()
        dependencies, missing = dependency_checks(self._commands)
        # Only the managed process can determine the effective adapter on upgrade.
        checks.extend(dependencies)
        if action == "install":
            checks.append(bluetooth_check(self._commands, simulate=simulate))
        level = self.terminal.results(checks)
        if level is ResultLevel.FAIL:
            return 1
        if missing and not self._install_dependencies(missing):
            self.terminal.write("Dependencies were not installed. No deployment changes were made.")
            return 1
        if missing:
            repeated, still_missing = dependency_checks(self._commands)
            self.terminal.heading("Dependency recheck")
            self.terminal.results(repeated)
            if still_missing:
                self.terminal.result(
                    CheckResult(
                        ResultLevel.FAIL,
                        "Dependencies",
                        "required packages are still missing; deployment was not started",
                    )
                )
                return 1
        web = False
        options: tuple[str, ...] = ()
        if action == "install":
            self.terminal.heading("Integration access")
            self.terminal.write(
                "Without a token, every local user and program can control the gateway. "
                "This option only works on loopback."
            )
            mode = (
                "token"
                if self.terminal.confirm(
                    "Protect the local API with a token (recommended)?", default=True
                )
                else "none"
            )
            if mode == "token":
                self.terminal.write(
                    "The API token will be shown once. It is separate from your "
                    "console password. Save it in a secure password manager."
                )
            else:
                options = ("none",)
            web = self.terminal.confirm(
                "Enable password sign-in over HTTPS on your trusted home network?"
            )
            if simulate:
                options = (mode, "--simulate")
        self.terminal.write(
            "The next step uses sudo for the dedicated service account, protected application "
            "directories, versioned installation and systemd service."
        )
        operation = "guided-upgrade" if action == "upgrade" else action
        if self._foreground(("sudo", "bash", str(script), operation, *options)) != 0:
            self.terminal.result(CheckResult(ResultLevel.FAIL, "Deployment", f"{action} failed"))
            return 1
        helper = (
            "sudo",
            "/opt/pitblu-core/current/venv/bin/python",
            "-I",
            "-m",
            "pitblu_core.first_run",
        )
        connection = os.environ.get("SSH_CONNECTION", "").split()
        hint = connection[2] if len(connection) == 4 and private(connection[2]) else ""
        if web and self._foreground((*helper, hint)) != 0:
            self.terminal.write(
                "pitblu-core is installed. Follow the console recovery steps before starting it."
            )
            return 1
        if (
            action == "install"
            and self.terminal.confirm("Enable and start pitblu-core now?", default=True)
            and self._foreground(("sudo", "systemctl", "enable", "--now", "pitblu-core.service"))
            != 0
        ):
            self.terminal.result(CheckResult(ResultLevel.FAIL, "Service", "could not start"))
            return 1
        port = self._installed_port()
        family = self._deployment_root / "current" / "api-family"
        ipv6 = family.is_file() and family.read_text().strip() == "6"
        result = self._post_install_check(
            port=port, ipv6=ipv6, simulate=simulate, upgrade=action == "upgrade"
        )
        if result:
            return result
        if action == "upgrade":
            status = self._foreground((*helper, "after-upgrade"))
            if status != NO_CONSOLE:
                return status
            self.terminal.write("Upgrade complete. The HTTPS console is off.")
            web = self.terminal.confirm(
                "Set up password access on your trusted home network and restart pitblu-core again?"
            )
            if web:
                if self._foreground((*helper, hint)) != 0:
                    self.terminal.write(
                        "Console setup stopped. See Console recovery in the User Guide."
                    )
                    return 1
                if self._foreground(("sudo", "systemctl", "restart", "pitblu-core.service")) != 0:
                    self.terminal.write("Restart failed. Check the service before trying again.")
                    return 1
                if self._post_install_check(port=port, ipv6=ipv6, upgrade=True):
                    return 1
        if web:
            return self._foreground((*helper, "check"))
        self.terminal.write("To enable HTTPS later, see Console recovery in the User Guide.")
        flags = "--ipv6 " if ipv6 else ""
        self.terminal.write(f"Optional terminal menu: pitblu-core-config {flags}--port {port}")
        return 0

    def _deployment_script(self) -> Path:
        if self.source_root is None:
            raise ApiError(
                "Install or upgrade from a fresh GitHub checkout using its "
                "pitblu-core-install launcher"
            )
        root = self.source_root.resolve()
        script = (root / "deploy" / "manage.sh").resolve()
        if script.parent != root / "deploy" or not script.is_file():
            raise ApiError("The source checkout does not contain deploy/manage.sh")
        return script

    def _install_dependencies(self, missing: Sequence[Dependency]) -> bool:
        packages = tuple(dependency.package for dependency in missing)
        self.terminal.write(f"Missing Debian packages: {', '.join(packages)}")
        if not self.terminal.confirm("Install these dependencies with apt?"):
            return False
        if self._foreground(("sudo", "apt-get", "update")) != 0:
            self.terminal.result(CheckResult(ResultLevel.FAIL, "Dependencies", "apt update failed"))
            return False
        command = ("sudo", "apt-get", "install", "--yes", *packages)
        if self._foreground(command) != 0:
            self.terminal.result(
                CheckResult(ResultLevel.FAIL, "Dependencies", "apt install failed")
            )
            return False
        self.terminal.result(CheckResult(ResultLevel.PASS, "Dependencies", "installed"))
        return True

    def _installed_port(self) -> int:
        try:
            port = int((self._deployment_root / "current" / "api-port").read_text().strip())
        except (OSError, ValueError):
            raise ApiError("Could not read the validated installation API port") from None
        if not 1 <= port <= 65535:
            raise ApiError("The validated installation API port is invalid")
        return port

    def _post_install_check(
        self, *, port: int, ipv6: bool, simulate: bool = False, upgrade: bool = False
    ) -> int:
        self.terminal.heading("Post-install checks")
        checks = (
            [service_check(self._commands)]
            if upgrade
            else service_checks(self._commands, simulate=simulate)
        )
        version = self._commands.run(
            (
                "/opt/pitblu-core/current/venv/bin/python",
                "-c",
                "from importlib.metadata import version; print(version('pitblu-core'))",
            ),
            timeout=10,
        )
        checks.append(
            CheckResult(
                ResultLevel.PASS
                if version.returncode == 0 and bool(version.stdout)
                else ResultLevel.FAIL,
                "Installed version",
                version.stdout if version.returncode == 0 and version.stdout else "unavailable",
            )
        )
        try:
            ApiClient(port=port, ipv6=ipv6).wait_for_health()
            checks.append(CheckResult(ResultLevel.PASS, "Local API", "healthy"))
        except ApiError as exc:
            checks.append(CheckResult(ResultLevel.FAIL, "Local API", str(exc)))
        return 1 if self.terminal.results(checks) is ResultLevel.FAIL else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="pitblu-core-install")
    subcommands = parser.add_subparsers(dest="command")
    check = subcommands.add_parser(
        "check", help="check host support and required dependencies", allow_abbrev=False
    )
    install = subcommands.add_parser(
        "install", help="perform a fresh native installation", allow_abbrev=False
    )
    for command in (check, install):
        command.add_argument(
            "--simulate",
            action="store_true",
            help="use synthetic iGrill readings without a physical Bluetooth controller",
        )
    subcommands.add_parser("upgrade", help="upgrade an existing native installation")
    return parser


def main(arguments: Sequence[str] | None = None, *, source_root: Path | None = None) -> int:
    args = build_parser().parse_args(arguments)
    application = InstallApplication(source_root=source_root)
    try:
        if args.command is None:
            return application.guided()
        if args.command == "check":
            return application.check(simulate=args.simulate)
        return application.deploy(
            args.command, simulate=args.command == "install" and args.simulate
        )
    except ApiError as exc:
        application.terminal.result(CheckResult(ResultLevel.FAIL, "Installer", str(exc)))
        return 1
    except KeyboardInterrupt:
        application.terminal.write(
            "\nInstallation cancelled. Review the messages above before retrying."
        )
        return 130
