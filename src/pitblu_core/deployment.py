"""Offline administrative state operations for native deployment."""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from collections.abc import Mapping
from contextlib import closing
from pathlib import Path

import yaml
from pydantic import ValidationError

from pitblu_core.auth import AdministratorTokens, CredentialError
from pitblu_core.configuration import ConfigurationManager, ModeError
from pitblu_core.storage import AdministrativeStore
from pitblu_core.system_checks import bluetooth_check
from pitblu_core.terminal import ResultLevel


class MissingConfiguration(ValueError):
    pass


def startup_message(error: Exception) -> str:
    """Never expose exception strings, paths, input values or validation payloads."""
    if isinstance(error, CredentialError):
        return (
            "Administrator credential missing or invalid. "
            "Stop the service and use pitblu-state bootstrap or recover."
        )
    if isinstance(error, MissingConfiguration):
        return "Startup file missing. Check PITBLU_CONFIG_FILE and restore the protected YAML."
    if isinstance(error, sqlite3.Error):
        return "Cannot open administrative state. Check database permissions and integrity."
    if isinstance(error, yaml.YAMLError):
        return "Invalid YAML. Check syntax in the startup file and environment settings."
    locations = (
        {tuple(item["loc"]) for item in error.errors(include_input=False)}
        if isinstance(error, ValidationError)
        else set()
    )
    if isinstance(error, ModeError) or any(loc[:1] == ("auth",) for loc in locations):
        return (
            "Invalid authentication mode. Set auth.mode to token or none in YAML. "
            "Remove obsolete overrides."
        )
    if () in locations or ("server", "bind") in locations:
        return (
            "Unsafe or invalid listener. Use loopback for none. "
            "Check server.bind and saved overrides."
        )
    if isinstance(error, (ValueError, OSError)):
        return "Cannot load configuration. Check YAML permissions, settings and saved overrides."
    return "Service startup failed. Check the service diagnostics and protected configuration."


def startup_configuration(
    store: AdministrativeStore,
    environment: Mapping[str, str],
) -> ConfigurationManager:
    filename = environment.get("PITBLU_CONFIG_FILE")
    if filename is not None and not Path(filename).is_file():
        raise MissingConfiguration("configured startup file is missing")
    configuration = ConfigurationManager(
        store,
        yaml_path=Path(filename) if filename else None,
        environ=environment,
    )
    if configuration.config.auth.mode == "token":
        AdministratorTokens(store).require_configured()
    return configuration


def backup_database(source: Path, destination: Path) -> None:
    """Create a new protected consistent backup, never overwrite an existing path."""
    if not source.is_file():
        raise ValueError("source database is missing")
    descriptor = os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(descriptor)
    try:
        with (
            closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as reader,
            closing(sqlite3.connect(destination)) as writer,
        ):
            reader.backup(writer)
            if writer.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                raise ValueError("database integrity check failed")
    except BaseException:
        destination.unlink()
        raise


def bootstrap(database: Path, *, recover: bool = False) -> None:
    if not sys.stdout.isatty():
        raise ValueError("token bootstrap requires a terminal; never redirect it to a log")
    store = AdministrativeStore(database)
    try:
        tokens = AdministratorTokens(store)
        if not recover and tokens.status().configured:
            print("Administrator token already configured; unchanged.")
        else:
            token = tokens.rotate() if recover else tokens.bootstrap()
            print("Save this administrator token securely; it is shown only once:")
            print(token)
    finally:
        store.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action",
        choices=(
            "bootstrap",
            "recover",
            "initialise",
            "provision",
            "backup",
            "validate",
            "runtime-port",
            "runtime-endpoint",
            "upgrade-check",
        ),
    )
    parser.add_argument("database", type=Path)
    parser.add_argument("destination", nargs="?", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    if args.action == "initialise":
        AdministrativeStore(args.database).close()
    elif args.action == "provision":
        if args.destination is None or not args.database.is_file():
            parser.error("provision requires an existing database and a new private file")
        with (
            closing(AdministrativeStore(args.database)) as store,
            args.destination.open("x", encoding="ascii") as private,
        ):
            private.write(AdministratorTokens(store).bootstrap() + "\n")
        print("Collect the administrator token from the protected initial-token file.")
    elif args.action in {"bootstrap", "recover"}:
        if args.action == "recover" and not args.database.is_file():
            parser.error("recovery requires an existing database")
        bootstrap(args.database, recover=args.action == "recover")
    elif args.action == "backup":
        if args.destination is None:
            parser.error("backup requires a new destination path")
        backup_database(args.database, args.destination)
        print("Database backup verified.")
    else:
        database = Path(os.environ.get("PITBLU_DATABASE_PATH", str(args.database)))
        if not database.is_file():
            parser.error("validation requires an existing database")
        try:
            checking = args.action == "upgrade-check"
            if checking and not os.environ.get("PITBLU_CONFIG_FILE"):
                raise MissingConfiguration
            with closing(AdministrativeStore(database, read_only=checking)) as store:
                configuration = startup_configuration(store, os.environ)
        except Exception as exc:
            raise SystemExit(startup_message(exc)) from None
        if checking:
            if configuration.config.simulation.enabled:
                print("simulated")
            else:
                radio = bluetooth_check()
                if radio.level != ResultLevel.PASS:
                    raise SystemExit(f"Physical upgrade requires Bluetooth. {radio.detail}")
                print("physical")
        elif args.action == "runtime-endpoint":
            family = "6" if configuration.config.server.bind == "::1" else "4"
            print(f"{family} {configuration.config.server.port}")
        elif args.action == "runtime-port":
            print(configuration.config.server.port)
        else:
            print("Managed startup configuration validated.")
