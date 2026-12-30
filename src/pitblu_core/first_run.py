"""Privileged, interactive setup and recovery of the HTTPS console."""

import getpass
import hashlib
import hmac
import json
import os
import re
import secrets
import socket
import ssl
import subprocess
import sys
import tempfile
import warnings
from dataclasses import asdict, dataclass
from http.client import HTTPSConnection
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path

from pitblu_core.terminal import Terminal

NO_CONSOLE = 10
ACCOUNT = Path("/etc/pitblu-core/console.json")
API_PORT = Path("/opt/pitblu-core/current/api-port")
OPENSSL = "/usr/bin/openssl"
NETWORKS = tuple(IPv4Network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


def private(address: str) -> bool:
    try:
        ip = IPv4Address(address)
    except ValueError:
        return False
    return any(ip in network for network in NETWORKS)


def valid_password(value: str) -> bool:
    return len(value.strip()) >= 15 and len(value) <= 128


def digest(password: str, salt: str) -> str:
    return hashlib.scrypt(
        password.encode(),
        salt=bytes.fromhex(salt),
        n=32768,
        r=8,
        p=3,
        maxmem=64 * 1024**2,
        dklen=32,
    ).hex()


@dataclass(frozen=True, repr=False)
class Account:
    address: str
    port: int
    username: str
    salt: str
    verifier: str
    certificate: str
    key: str

    @property
    def host(self) -> str:
        return f"{self.address}:{self.port}"

    def verify(self, username: str, password: str) -> bool:
        valid = hmac.compare_digest(digest(password, self.salt), self.verifier)
        return valid and username == self.username

    def context(self) -> ssl.SSLContext:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        with tempfile.TemporaryDirectory() as tmp:
            pem = Path(tmp) / "identity.pem"
            pem.write_text(self.key + self.certificate, encoding="ascii")
            context.load_cert_chain(pem, password=b"")
        return context

    @classmethod
    def read(cls, path: Path) -> "Account":
        info = path.lstat()
        parent = path.parent.stat()
        if (
            parent.st_uid != 0
            or parent.st_mode & 0o022
            or path.parent.is_symlink()
            or info.st_uid != 0
            or info.st_gid != parent.st_gid
            or info.st_mode & 0o137
            or path.is_symlink()
            or not path.is_file()
        ):
            raise ValueError("Unsafe console file")
        account = cls(**json.loads(path.read_text(encoding="utf8")))
        if (
            not isinstance(account.address, str)
            or not private(account.address)
            or type(account.port) is not int
            or not 1024 <= account.port <= 65535
            or not re.fullmatch("[A-Za-z0-9._-]{1,64}", account.username)
            or not re.fullmatch("[0-9a-f]{32}", account.salt)
            or not re.fullmatch("[0-9a-f]{64}", account.verifier)
            or not isinstance(account.key, str)
            or not isinstance(account.certificate, str)
        ):
            raise ValueError("Invalid console endpoint")
        return account


def generate(address: str, port: int, username: str, password: str) -> Account:
    if not private(address) or not 1024 <= port <= 65535:
        raise ValueError("Select a private address and unprivileged port.")
    salt = secrets.token_hex(16)
    with tempfile.TemporaryDirectory() as tmp:
        key = Path(tmp) / "key.pem"
        cert = Path(tmp) / "cert.pem"
        subprocess.run(
            [
                OPENSSL,
                "req",
                "-x509",
                "-newkey",
                "ec",
                "-pkeyopt",
                "ec_paramgen_curve:P-256",
                "-nodes",
                "-days",
                "365",
                "-sha256",
                "-subj",
                "/CN=pitblu-core",
                "-addext",
                f"subjectAltName=IP:{address}",
                "-addext",
                "basicConstraints=critical,CA:FALSE",
                "-addext",
                "extendedKeyUsage=serverAuth",
                "-keyout",
                str(key),
                "-out",
                str(cert),
            ],
            check=True,
            timeout=30,
            stdin=subprocess.DEVNULL,
            capture_output=True,
        )
        account = Account(
            address,
            port,
            username,
            salt,
            digest(password, salt),
            cert.read_text("ascii"),
            key.read_text("ascii"),
        )
        account.context()
        return account


def save(account: Account, path: Path, group: int, *, create_only: bool = False) -> None:
    if sys.platform == "win32":
        raise OSError("Managed installation requires Linux")
    # Publish the key, verifier and address as a single root-owned generation.
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        new = Path(tmp) / "account"
        new.write_text(json.dumps(asdict(account)), encoding="utf8")
        os.chown(new, 0, group)
        new.chmod(0o640)
        if create_only:
            # Never overwrite an account created since the upgrade check.
            os.link(new, path)
        else:
            new.replace(path)


def configure(terminal: Terminal, suggestion: str, api_port: int) -> Account:
    if not terminal.interactive or not sys.stderr.isatty():
        raise ValueError("Use a private terminal.")
    while True:
        address = terminal.ask(
            "Pi private IPv4 address", default=suggestion if private(suggestion) else None
        )
        raw = terminal.ask("HTTPS console port", default="8443")
        if private(address) and re.fullmatch("[0-9]{4,5}", raw) and 1024 <= int(raw) <= 65535:
            port = int(raw)
            if port != api_port:
                try:
                    with socket.socket() as probe:
                        probe.bind((address, port))
                    break
                except OSError:
                    pass
        terminal.write(
            "Use a private Pi address and a free port (1024-65535) separate from the API."
        )
    while True:
        name = terminal.ask("Console username (letters, numbers, dot, dash or underscore)")
        if re.fullmatch("[A-Za-z0-9._-]{1,64}", name):
            break
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        while True:
            password = terminal.secret("New console password (15 to 128 characters)")
            if valid_password(password) and password == terminal.secret("Repeat password"):
                return generate(address, port, name, password)
            terminal.write("Check the password length and make sure both entries match.")


def describe(account: Account, terminal: Terminal) -> None:
    fingerprint = hashlib.sha256(ssl.PEM_cert_to_DER_cert(account.certificate)).hexdigest().upper()
    terminal.write(f"Console address  https://{account.host}/")
    terminal.write(
        "Compare the browser certificate SHA-256 fingerprint before sign-in. Stop if different."
    )
    terminal.write(":".join(fingerprint[i : i + 2] for i in range(0, len(fingerprint), 2)))


def check(account: Account) -> None:
    # Trust this exact local certificate, never an arbitrary service on the selected port.
    context = ssl.create_default_context(cadata=account.certificate)
    connection = HTTPSConnection(account.address, account.port, context=context, timeout=5)
    try:
        connection.request("GET", "/")
        response = connection.getresponse()
        if response.status != 200 or b'data-mode="password"' not in response.read(32768):
            raise ValueError("Console not ready")
    finally:
        connection.close()


def finish(terminal: Terminal, *, upgrade: bool = False) -> int:
    if upgrade:
        try:
            ACCOUNT.lstat()
        except FileNotFoundError:
            return NO_CONSOLE
    account = Account.read(ACCOUNT)
    check(account)
    describe(account, terminal)
    terminal.write("Open the address in your browser and sign in to check your thermometers.")
    return 0


def main() -> int:
    if sys.platform == "win32":
        return 1
    import grp

    terminal = Terminal()
    if os.geteuid() != 0 or not terminal.interactive:
        return 1
    if sys.argv[1:] in (["check"], ["after-upgrade"]):
        return finish(terminal, upgrade=sys.argv[1] == "after-upgrade")
    if sys.argv[1:] == ["show"]:
        describe(Account.read(ACCOUNT), terminal)
        return 0
    create_only = len(sys.argv) == 2
    if create_only and sys.argv[1] and not private(sys.argv[1]):
        return 1
    if len(sys.argv) > 2 or (create_only and ACCOUNT.exists()):
        return 1
    if ACCOUNT.exists() and not terminal.confirm(
        "Replace console credentials and certificate on restart?"
    ):
        return 1
    terminal.heading("pitblu-core console")
    terminal.write("Use a new password.  Keep it separate from your Pi password and API token.")
    port = int(API_PORT.read_text().strip())
    account = configure(terminal, sys.argv[1] if len(sys.argv) == 2 else "", port)
    save(account, ACCOUNT, grp.getgrnam("pitblu-core").gr_gid, create_only=create_only)
    if len(sys.argv) == 1:
        describe(account, terminal)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (Exception, KeyboardInterrupt):
        sys.exit(
            "Console setup stopped. Check the address, OpenSSL and terminal. See the User Guide."
        )
