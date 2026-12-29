"""Offline administrative state operations for native deployment."""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from collections.abc import Mapping
from contextlib import closing
from pathlib import Path

from pitblu_core.auth import AdministratorTokens
from pitblu_core.configuration import ConfigurationManager
from pitblu_core.storage import AdministrativeStore


def startup_configuration(
    store: AdministrativeStore,
    environment: Mapping[str, str],
) -> ConfigurationManager:
    filename = environment.get("PITBLU_CONFIG_FILE")
    if filename is not None and not Path(filename).is_file():
        raise ValueError("configured startup file is missing")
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
        store = AdministrativeStore(database)
        try:
            configuration = startup_configuration(store, os.environ)
        except Exception:
            raise SystemExit(
                "Managed startup configuration is invalid; no values are displayed."
            ) from None
        finally:
            store.close()
        if args.action == "runtime-endpoint":
            family = "6" if configuration.config.server.bind == "::1" else "4"
            print(f"{family} {configuration.config.server.port}")
        elif args.action == "runtime-port":
            print(configuration.config.server.port)
        else:
            print("Managed startup configuration validated.")
