"""How to reach a running PhotoCraft, and where the pictures cross.

Two routes lead to one. PhotoCraft 0.24 publishes its own control connection (`agent-connection.json` in its
settings folder) while the person lets agents in, and needs nothing from us: the `agent_link` route. For 0.23, or
for a PhotoCraft that is not letting agents in, `fugue-photocraft launch` starts one with the control channel on
and records it: the `launch` route. `find` is the one way to get a `Session`, trying the agent link first.
"""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import shutil
import socket
import subprocess
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from .codes import Code
from .control import ControlClient, ControlError, NotReachable, UnsupportedVersion

APP = "fugue-photocraft"
_children: list[subprocess.Popen[bytes]] = []
LAUNCH_WAIT = 30.0  # seconds PhotoCraft gets to open its control port
LINK_FORMAT = 1  # the `version` of agent-connection.json this companion reads
LINK_SUBFOLDER = "fugue-photocraft"  # ours, inside the agent folders PhotoCraft lets agents use

Route = Literal["agent_link", "launch"]

NOT_LAUNCHED = (
    "PhotoCraft was not started by `fugue-photocraft launch`. Run that first, then select and fill in that PhotoCraft."
)


class NotLaunched(Exception):
    """There is no PhotoCraft to reach. The message says what to do; `code` is the stable form of the reason."""

    def __init__(self, message: str, code: Code = Code.NOT_LAUNCHED) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Session:
    route: Route
    port: int
    token_file: str
    pid: int | None = None
    exchange: str | None = None  # the `launch` route's folder, PhotoCraft's read and write root

    @property
    def token_path(self) -> Path:
        return Path(self.token_file)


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


def jobs_dir(environ: Mapping[str, str]) -> Path:
    """The records of jobs with variations, which `pick`, `keep` and `discard` act on."""
    return _private_dir(runtime_dir(environ) / "jobs")


def variations_dir(environ: Mapping[str, str]) -> Path:
    """What a job with variations keeps until it is ended: Fugue's result and a picture of each variation."""
    return _private_dir(cache_dir(environ) / "variations")


def session_file(environ: Mapping[str, str]) -> Path:
    return runtime_dir(environ) / "session.json"


def connect(started: Session, *, timeout: float = 120.0) -> ControlClient:
    """Open the control channel of `started`. A PhotoCraft that is gone is told with what to do about it."""
    try:
        return ControlClient.connect_with_token_file(started.port, started.token_path, timeout=timeout)
    except NotReachable as error:
        hint = (
            "Start it again with `fugue-photocraft launch`."
            if started.route == "launch"
            else "Is PhotoCraft still open, with agent access on?"
        )
        raise NotReachable(f"{error} {hint}") from error.__cause__


def settings_dir(environ: Mapping[str, str]) -> Path:
    """PhotoCraft's settings folder: where it keeps `config.toml` and publishes `agent-connection.json`."""
    if environ.get("PHOTOCRAFT_CONFIG_DIR"):
        return Path(environ["PHOTOCRAFT_CONFIG_DIR"])
    home = Path(environ.get("HOME") or Path.home())
    return Path(environ.get("XDG_CONFIG_HOME") or home / ".config") / "photocraft"


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # someone else's process, but there
    return True


def _listening(port: int) -> bool:
    """Whether anything accepts a connection on the loopback port. Nothing is sent."""
    try:
        socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
    except OSError:
        return False
    return True


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _agent_link(environ: Mapping[str, str]) -> Session | None:
    """PhotoCraft's own published connection, when it is live. A file left by a crash names a dead pid or a port
    nothing listens on: that is "not running", and nothing is sent to it."""
    data = _read_json(settings_dir(environ) / "agent-connection.json")
    if not data or data.get("version") != LINK_FORMAT:
        return None
    pid, port, token_file = data.get("pid"), data.get("port"), data.get("tokenFile")
    if not (isinstance(pid, int) and isinstance(port, int) and isinstance(token_file, str)):
        return None
    if not (_alive(pid) and _listening(port)):
        return None
    return Session(route="agent_link", port=port, token_file=token_file, pid=pid)


def _launch_session(environ: Mapping[str, str]) -> Session | None:
    data = _read_json(session_file(environ))
    if not data:
        return None
    try:
        pid = data.get("pid")
        started = Session(
            route="launch",
            port=int(data["port"]),
            token_file=str(data["token_file"]),
            pid=pid if isinstance(pid, int) else None,
            exchange=str(data["exchange"]),
        )
    except (KeyError, TypeError, ValueError):
        return None
    return None if started.pid is not None and not _alive(started.pid) else started


def running_photocraft(proc: Path = Path("/proc")) -> bool:
    """Whether a PhotoCraft desktop process is running, by its name."""
    for entry in proc.iterdir():
        if entry.name.isdigit():
            try:
                if (entry / "comm").read_text().strip() == "photocraft":
                    return True
            except OSError:
                continue
    return False


def agent_link_off(environ: Mapping[str, str]) -> str:
    """How to let programs in. PhotoCraft 0.24 has no switch for it in its window on Linux without the ArtCraft
    Launcher: Preferences' Control Port is saved but turns nothing on (`connectAgents`, "not in the dialog").
    PhotoCraft rewrites the file, so it must be closed while the line changes."""
    config = settings_dir(environ) / "config.toml"
    return (
        "PhotoCraft is open but is not letting other programs in. Close PhotoCraft, set "
        f"connectAgents = true in the [integrations] section of {config}, and open it again."
    )


def find(environ: Mapping[str, str]) -> Session:
    """The PhotoCraft to work with: its own agent link if live, else the one `launch` started.

    Raises NotLaunched with the code that says why there is none: `agent_link_off` when a PhotoCraft is running
    but is not letting programs in, else `not_launched`.
    """
    found = _agent_link(environ) or _launch_session(environ)
    if found:
        return found
    if running_photocraft():
        raise NotLaunched(agent_link_off(environ), Code.AGENT_LINK_OFF)
    raise NotLaunched(NOT_LAUNCHED, Code.NOT_LAUNCHED)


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


DESKTOP_ENTRY = "ai.storyteller.photocraft.desktop"  # the menu's PhotoCraft (its AppImage installs this one)
_FIELD_CODES = {f"%{c}" for c in "fFuUdDnNickvm"}


@dataclass(frozen=True)
class Binary:
    """The PhotoCraft `launch` starts: the command (program first) and where it came from."""

    command: tuple[str, ...]
    source: Literal["PHOTOCRAFT_BIN", "desktop_entry", "PATH"]

    @property
    def path(self) -> str:
        return self.command[0]

    def as_json(self) -> dict[str, str]:
        return {"path": self.path, "source": self.source}


def _desktop_entry(environ: Mapping[str, str]) -> Path | None:
    """The first PhotoCraft desktop entry in the XDG data dirs, in the order the menu reads them."""
    home = Path(environ.get("XDG_DATA_HOME") or Path(environ.get("HOME", "~")).expanduser() / ".local/share")
    dirs = [home, *(Path(d) for d in (environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":") if d)]
    return next((d / "applications" / DESKTOP_ENTRY for d in dirs if (d / "applications" / DESKTOP_ENTRY).is_file()),
                None)  # fmt: skip


def exec_command(entry: str) -> list[str]:
    """The `Exec` of a desktop entry as arguments, per the Desktop Entry spec: quotes undone, field codes dropped."""
    value, group = None, None
    for line in entry.splitlines():
        line = line.strip()
        if line.startswith("["):
            group = line
        elif group == "[Desktop Entry]" and line.split("=", 1)[0].strip() == "Exec" and "=" in line:
            value = line.split("=", 1)[1].strip()
            break
    if value is None:
        return []
    # The key file's string escapes first, then the Exec quoting: in "..." a backslash escapes " ` $ and itself.
    value = value.replace("\\\\", "\0").replace("\\s", " ").replace("\\t", "\t").replace("\\n", "\n")
    value = value.replace("\\r", "\r").replace("\0", "\\")
    args, current, quoted, started, i = [], "", False, False, 0
    while i < len(value):
        char = value[i]
        if quoted and char == "\\" and i + 1 < len(value):
            current, i = current + value[i + 1], i + 2
            continue
        if char == '"':
            quoted, started = not quoted, True
        elif char == " " and not quoted:
            if started:
                args.append(current)
            current, started = "", False
        else:
            current, started = current + char, True
        i += 1
    if started:
        args.append(current)
    return [arg.replace("%%", "%") for arg in args if arg not in _FIELD_CODES]


def _runnable(program: str, environ: Mapping[str, str]) -> str | None:
    return shutil.which(program, path=environ.get("PATH"))


def photocraft_binary(environ: Mapping[str, str]) -> Binary:
    """`$PHOTOCRAFT_BIN`, else what the menu's PhotoCraft entry runs, else `photocraft` on PATH.

    The menu comes before PATH because a person who installed the AppImage launches that one, while an older
    package may still leave `photocraft` on PATH.
    """
    if environ.get("PHOTOCRAFT_BIN"):
        found = _runnable(environ["PHOTOCRAFT_BIN"], environ)
        if not found:
            raise NotLaunched(f"PHOTOCRAFT_BIN is {environ['PHOTOCRAFT_BIN']}, which is not a program that can run.")
        return Binary((found,), "PHOTOCRAFT_BIN")
    entry = _desktop_entry(environ)
    if entry:
        with contextlib.suppress(OSError, UnicodeDecodeError):
            command = exec_command(entry.read_text(encoding="utf-8"))
            found = _runnable(command[0], environ) if command else None
            if found:
                return Binary((found, *command[1:]), "desktop_entry")
    found = _runnable("photocraft", environ)
    if not found:
        raise NotLaunched(
            f"PhotoCraft is not installed: no runnable {DESKTOP_ENTRY} menu entry and no `photocraft` on PATH. "
            "Set PHOTOCRAFT_BIN to its path."
        )
    return Binary((found,), "PATH")


def launch(extra_args: list[str], environ: Mapping[str, str], binary: Binary | None = None) -> Session:
    """Start PhotoCraft (`binary`, else `photocraft_binary`) with its control channel on, and record where `fill`
    finds it."""
    binary = binary or photocraft_binary(environ)
    token = runtime_dir(environ) / "token"
    ensure_token(token)
    exchange = exchange_dir(environ)
    port = free_port()
    log_path = cache_dir(environ) / "photocraft.log"
    # In a session of its own, with no terminal: PhotoCraft goes on after this command ends.
    with log_path.open("ab") as log:
        process = subprocess.Popen(
            [
                *binary.command,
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
    session = Session(route="launch", port=port, token_file=str(token), exchange=str(exchange), pid=process.pid)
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
    session_file(environ).write_text(
        json.dumps({"port": port, "token_file": str(token), "exchange": str(exchange), "pid": process.pid})
    )
    return session


@dataclass(frozen=True)
class HandOver:
    """Where the pictures cross, as PhotoCraft's automation roots allow."""

    out: Path  # PhotoCraft saves here (under its write root); Fugue reads from here
    back: Path  # Fugue writes here (under its read root); PhotoCraft opens from here
    subdir: str  # what PhotoCraft's own relative paths start with: "" or "fugue-photocraft/"

    def tidy(self) -> None:
        """Take away our subfolder inside the person's agent folders, when nothing is left in it."""
        if self.subdir:
            for folder in {self.out, self.back}:
                with contextlib.suppress(OSError):  # not empty, or already gone
                    folder.rmdir()


def default_agent_folder(environ: Mapping[str, str]) -> Path:
    """`Documents/ArtCraft/Agents/PhotoCraft` in the XDG Documents folder, else in ~/Documents. What PhotoCraft
    uses for a root the person left empty."""
    home = Path(environ.get("HOME") or Path.home())
    documents = environ.get("XDG_DOCUMENTS_DIR")
    if not documents:
        config = Path(environ.get("XDG_CONFIG_HOME") or home / ".config")
        try:
            lines = (config / "user-dirs.dirs").read_text().splitlines()
        except OSError:
            lines = []
        for line in lines:
            name, _, value = line.partition("=")
            if name.strip() == "XDG_DOCUMENTS_DIR":
                documents = value.strip().strip('"').replace("$HOME", str(home))
    return Path(documents or home / "Documents") / "ArtCraft" / "Agents" / "PhotoCraft"


def agent_roots(client: ControlClient, environ: Mapping[str, str]) -> tuple[Path, Path]:
    """The read and write roots PhotoCraft gives agents. PhotoCraft says the folders the person chose
    (`prefs.get integrations`); a root left empty is its default agent folder, which it creates when the link starts."""
    saved = client.execute("prefs.get", {"path": "integrations"})
    if not isinstance(saved, dict):
        raise ControlError("PhotoCraft did not say which folders agents may use.")
    default = default_agent_folder(environ)
    roots = []
    for key in ("readRoot", "writeRoot"):
        root = Path(saved.get(key) or default)
        if not root.is_dir():
            raise ControlError(f"PhotoCraft's agent folder {root} ({key}) is not a folder this companion can see.")
        roots.append(root)
    return roots[0], roots[1]


def hand_over(started: Session, client: ControlClient, environ: Mapping[str, str]) -> HandOver:
    """The folders for this job. `launch` gave PhotoCraft one; the agent link has the person's own agent folders,
    and a subfolder of each is ours."""
    if started.route == "launch":
        assert started.exchange
        folder = Path(started.exchange)
        return HandOver(out=folder, back=folder, subdir="")
    read, write = agent_roots(client, environ)
    out, back = write / LINK_SUBFOLDER, read / LINK_SUBFOLDER
    for folder in (out, back):
        folder.mkdir(parents=True, exist_ok=True)
    return HandOver(out=out, back=back, subdir=f"{LINK_SUBFOLDER}/")
