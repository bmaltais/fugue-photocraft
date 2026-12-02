"""Where `launch` puts what `fill` needs: the control port, the token file and the exchange folder."""

from __future__ import annotations

import json
import os
import secrets
import shutil
import socket
import subprocess
import time
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path

from .control import ControlClient, ControlError, UnsupportedVersion

APP = "fugue-photocraft"
_children: list[subprocess.Popen[bytes]] = []
LAUNCH_WAIT = 30.0  # seconds PhotoCraft gets to open its control port


class NotLaunched(Exception):
    """PhotoCraft was not started by `fugue-photocraft launch`. The message says what to do."""


@dataclass(frozen=True)
class Session:
    port: int
    token_file: str
    exchange: str  # PhotoCraft's automation read and write root
    pid: int | None = None

    @property
    def token_path(self) -> Path:
        return Path(self.token_file)

    @property
    def exchange_path(self) -> Path:
        return Path(self.exchange)


def _private_dir(path: Path) -> Path:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.chmod(0o700)
    return path


def runtime_dir(environ: Mapping[str, str]) -> Path:
    """$XDG_RUNTIME_DIR/fugue-photocraft, kept private. Without that variable, a private folder in /tmp."""
    base = environ.get("XDG_RUNTIME_DIR")
    root = Path(base) if base else Path(f"/tmp/{APP}-{os.getuid()}")
    return _private_dir(root / APP if base else root)


def cache_dir(environ: Mapping[str, str]) -> Path:
    base = environ.get("XDG_CACHE_HOME") or str(Path(environ.get("HOME", str(Path.home()))) / ".cache")
    return _private_dir(Path(base) / APP)


def exchange_dir(environ: Mapping[str, str]) -> Path:
    return _private_dir(cache_dir(environ) / "exchange")


def results_dir(environ: Mapping[str, str]) -> Path:
    """Where a result is kept when it could not be pasted into the document."""
    return _private_dir(cache_dir(environ) / "results")


def session_file(environ: Mapping[str, str]) -> Path:
    return runtime_dir(environ) / "session.json"


def load(environ: Mapping[str, str]) -> Session:
    try:
        data = json.loads(session_file(environ).read_text())
        return Session(**data)
    except (OSError, ValueError, TypeError):
        raise NotLaunched(
            "PhotoCraft was not started by `fugue-photocraft launch`. Run that first, "
            "then select and fill in that PhotoCraft."
        ) from None


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def ensure_token(path: Path) -> None:
    """A token file only the person can read, made when missing and kept when there."""
    if not path.exists():
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as handle:
            handle.write(secrets.token_hex(32))
    path.chmod(0o600)


def photocraft_binary(environ: Mapping[str, str]) -> str:
    wanted = environ.get("PHOTOCRAFT_BIN", "photocraft")
    found = shutil.which(wanted, path=environ.get("PATH"))
    if not found:
        raise NotLaunched("PhotoCraft is not installed: no `photocraft` on PATH. Set PHOTOCRAFT_BIN to its path.")
    return found


def launch(extra_args: list[str], environ: Mapping[str, str]) -> Session:
    """Start PhotoCraft with its control channel on, and record where `fill` finds it."""
    binary = photocraft_binary(environ)
    token = runtime_dir(environ) / "token"
    ensure_token(token)
    exchange = exchange_dir(environ)
    port = free_port()
    log_path = cache_dir(environ) / "photocraft.log"
    # In a session of its own, with no terminal: PhotoCraft goes on after this command ends.
    with log_path.open("ab") as log:
        process = subprocess.Popen(
            [
                binary,
                "--control", str(port),
                "--control-token-file", str(token),
                "--automation-read-root", str(exchange),
                "--automation-write-root", str(exchange),
                *extra_args,
            ],
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            env=dict(environ),
        )  # fmt: skip
    _children.append(process)  # kept so Popen does not warn about a child that outlives its handle
    session = Session(port=port, token_file=str(token), exchange=str(exchange), pid=process.pid)
    deadline = time.monotonic() + LAUNCH_WAIT
    while True:
        try:
            ControlClient.connect_with_token_file(port, token, timeout=10).close()
            break
        except UnsupportedVersion:
            raise
        except ControlError as error:
            code = process.poll()
            if code is not None:
                raise NotLaunched(
                    f"PhotoCraft exited (code {code}) without opening its control port. If PhotoCraft was "
                    f"already running, close it and run launch again. Its log is "
                    f"{log_path}."
                ) from None
            if time.monotonic() > deadline:
                raise NotLaunched(
                    f"PhotoCraft did not open its control port within {LAUNCH_WAIT:.0f} s: {error}"
                ) from None
            time.sleep(0.25)
    session_file(environ).write_text(json.dumps(asdict(session)))
    return session
