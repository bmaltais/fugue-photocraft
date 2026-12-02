"""Fugue through its command line: `fugue canvas import`, `canvas act`, `canvas export`, all with --json."""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

KILL_AFTER = 30.0  # seconds after a cancel before Fugue is made to stop


class FugueError(Exception):
    """Fugue said no, or could not be started. The message is Fugue's, as far as it gave one."""

    def __init__(self, message: str, code: str | None = None) -> None:
        super().__init__(message)
        self.code = code  # Fugue's error code (`selection_nothing`), when it gave one


# Fugue ends a failed `canvas act` with how many of its runs finished: noise for a single run.
RUNS_FINISHED = re.compile(r"\s*\(\d+ of \d+ run\(s\) finished\.\)$")


class Cancelled(Exception):
    """The person cancelled; Fugue was stopped."""


def locate(environ: Mapping[str, str] | None = None) -> str:
    """`FUGUE_BIN`, else `fugue` on PATH."""
    environ = os.environ if environ is None else environ
    wanted = environ.get("FUGUE_BIN")
    if wanted:
        found = shutil.which(wanted)
        if not found:
            raise FugueError(f"FUGUE_BIN is set to {wanted}, which is not an executable file.")
        return found
    found = shutil.which("fugue", path=environ.get("PATH"))
    if not found:
        raise FugueError("Fugue is not installed: no `fugue` on PATH. Install it, or set FUGUE_BIN to its path.")
    return found


def words(reply: dict[str, Any]) -> str:
    """The text of a failed `--json` reply: each error's message, with its hint."""
    parts = []
    for error in reply.get("errors") or []:
        text = str(error.get("message", "")).strip()
        if error.get("code") == "selection_nothing":
            # "Nothing matched “a giraffe”. Try fewer words." says it all: the hint is the engine's (no box to segment).
            text = RUNS_FINISHED.sub("", text)
        elif error.get("hint"):
            text += f" ({str(error['hint']).strip()})"
        if text:
            parts.append(text)
    return " ".join(parts)


class Fugue:
    def __init__(self, binary: str, *, echo: Callable[[str], None] | None = None) -> None:
        self.binary = binary
        self._echo = echo or (lambda line: print(line, file=sys.stderr, flush=True))
        self._process: subprocess.Popen[str] | None = None
        self._cancelled = threading.Event()
        self._told: set[str] = set()

    def cancel(self) -> None:
        """Ctrl+C for Fugue: its run is cancelled. Safe to call from a signal handler."""
        self._cancelled.set()
        process = self._process
        if process is not None and process.poll() is None:
            process.send_signal(signal.SIGINT)

    def raise_if_cancelled(self) -> None:
        if self.cancelled:
            raise Cancelled

    @property
    def cancelled(self) -> bool:
        return self._cancelled.is_set()

    def run(self, args: list[str], on_line: Callable[[str], None] | None = None) -> dict[str, Any]:
        """Run `fugue <args> --json` and return its `data`. Raise Cancelled or FugueError.

        `on_line` sees each line Fugue writes to stderr, from the thread that reads it.
        """
        if self.cancelled:
            raise Cancelled
        command = [self.binary, *args, "--json"]
        try:
            # Its own session, so a Ctrl+C in the terminal reaches Fugue only through cancel().
            process = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=True,
            )
        except OSError as error:
            raise FugueError(f"Fugue could not be started ({error.strerror or error}).") from error
        self._process = process
        tail: list[str] = []
        out: list[str] = []
        readers = [
            threading.Thread(target=self._read_progress, args=(process, tail, on_line), daemon=True),
            threading.Thread(target=lambda: out.append(process.stdout.read()), daemon=True),  # type: ignore[union-attr]
        ]
        for reader in readers:
            reader.start()
        cancel_seen: float | None = None
        try:
            while True:
                try:
                    process.wait(timeout=0.2)
                    break
                except subprocess.TimeoutExpired:
                    if self.cancelled and cancel_seen is None:
                        cancel_seen = time.monotonic()
                    if cancel_seen is not None and time.monotonic() - cancel_seen > KILL_AFTER:
                        process.kill()
        finally:
            self._process = None
            for reader in readers:
                reader.join(timeout=2)
            for pipe in (process.stdout, process.stderr):
                if pipe is not None:
                    pipe.close()
        if self.cancelled:
            raise Cancelled
        return self._data("".join(out), process.returncode, tail)

    def pictures_of(self, canvas: str, layers: list[str], paths: list[Path], width: int) -> list[str | None]:
        """A picture of the canvas with only `layers[i]` of `layers` shown, saved as `paths[i]`, `width` px wide.

        The canvas is changed (which layer is shown), so this is for the end of a job. A picture Fugue could not make
        is None; Fugue stopping or being cancelled is not swallowed.
        """
        made: list[str | None] = []
        for shown, path in zip(layers, paths, strict=True):
            try:
                self.run(["canvas", "layer", "set", canvas, *layers, "--visible", "false"])
                self.run(["canvas", "layer", "set", canvas, shown, "--visible", "true"])
                self.run(["canvas", "export", canvas, str(path), "--width", str(width)])
                made.append(str(path))
            except FugueError:
                made.append(None)
        return made

    def query(self, args: list[str], timeout: float = 10.0) -> dict[str, Any]:
        """A short read-only call (`runs list`): `fugue <args> --json`, its `data`, no cancel. Raise FugueError."""
        try:
            done = self._capture(args, timeout)
        except (OSError, subprocess.SubprocessError) as error:
            raise FugueError(f"Fugue could not be asked ({error}).") from error
        return self._data(done.stdout, done.returncode, done.stderr.splitlines()[-1:])

    def _capture(self, args: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
        """`fugue <args> --json` run to its end: the one place the short calls start a process (tests replace it)."""
        return subprocess.run(
            [self.binary, *args, "--json"],
            capture_output=True,
            text=True,
            timeout=timeout,
            start_new_session=True,
        )

    def remove_canvas(self, canvas: str) -> None:
        """Delete the canvas a job made, so fills do not pile up in the person's canvas list.

        Runs even after a cancel (the cancel is over by now) and never raises: a failed clean-up must not
        turn a good fill into a failed one. A Fugue without `canvas rm` (a usage error) keeps the canvas;
        that is said once.
        """
        try:
            done = self._capture(["canvas", "rm", canvas], 30)
            reply = json.loads(done.stdout)
        except (OSError, ValueError, subprocess.SubprocessError):
            self._say_kept(f"Could not remove the canvas {canvas} from Fugue; it stays.")
            return
        if isinstance(reply, dict) and reply.get("ok") and done.returncode == 0:
            return
        errors = reply.get("errors") if isinstance(reply, dict) else None
        if any(isinstance(e, dict) and e.get("code") == "usage" for e in errors or []):
            self._say_kept(
                "This Fugue cannot remove canvases (`canvas rm` needs a newer one); the canvases of fills stay."
            )
        else:
            self._say_kept(f"Could not remove the canvas {canvas} from Fugue; it stays.")

    def _say_kept(self, text: str) -> None:
        if text not in self._told:
            self._told.add(text)
            self._echo(text)

    def _read_progress(
        self, process: subprocess.Popen[str], tail: list[str], on_line: Callable[[str], None] | None
    ) -> None:
        assert process.stderr is not None
        for line in process.stderr:
            line = line.rstrip()
            if line:
                tail.append(line)
                del tail[:-5]
                self._echo(line)
                if on_line:
                    on_line(line)

    @staticmethod
    def _data(out: str, code: int, tail: list[str]) -> dict[str, Any]:
        try:
            reply = json.loads(out)
        except ValueError:
            reply = None
        if isinstance(reply, dict) and reply.get("ok") and code == 0:
            return reply.get("data") or {}
        said = words(reply) if isinstance(reply, dict) else ""
        errors = reply.get("errors") if isinstance(reply, dict) else None
        first = errors[0].get("code") if errors and isinstance(errors[0], dict) else None
        raise FugueError(said or (tail[-1] if tail else f"Fugue stopped with exit code {code}."), first)
