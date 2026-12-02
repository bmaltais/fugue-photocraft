"""The command line: `launch`, `status` and `fill --prompt TEXT`, each with `--json` for a program that reads them.

With `--json` the one thing on stdout is JSON: an object for `status` and `launch`, one object per line for `fill`.
What a person would read goes to stderr as before.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import signal
import sys
import threading
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from . import fugue as fugue_module
from . import session as session_module
from . import status as status_module
from .actions import ACTIONS, Action, Params
from .control import ControlClient, ControlError
from .fugue import Fugue, FugueError
from .job import Job, State
from .photocraft import PhotoCraft
from .pipeline import Setup, run_job
from .previews import Previews

EXIT_FAILED = 1
EXIT_CANCELLED = 130


def say(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


class JsonLines:
    """Writes one JSON object per line to stdout, flushed, from any thread. A reader that has gone is not an error."""

    def __init__(self) -> None:
        self._lock = threading.Lock()

    def __call__(self, event: Mapping[str, Any]) -> None:
        with self._lock, contextlib.suppress(BrokenPipeError):
            print(json.dumps(event), flush=True)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fugue-photocraft",
        description="Use Fugue from inside PhotoCraft: select an area, give a prompt, get one masked layer back.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    launch = commands.add_parser(
        "launch",
        help="start PhotoCraft with its control channel on (anything after -- goes to PhotoCraft)",
        description="Start PhotoCraft with its control channel on a free loopback port, a private token and an "
        "exchange folder, and record where `fill` finds them. Anything after -- is passed to PhotoCraft.",
    )
    status = commands.add_parser("status", help="say whether PhotoCraft is there, and what it has open and selected")
    fill = commands.add_parser("fill", help="fill the active document's selection from a prompt")
    fill.add_argument("--prompt", required=True, help="what to draw in the selection")
    fill.add_argument("--seed", type=int, help="the random seed (default: Fugue picks one)")
    for command in (launch, status, fill):
        command.add_argument("--json", action="store_true", help="print JSON for a program to read, not text")
    return parser


def split_passthrough(argv: Sequence[str]) -> tuple[list[str], list[str]]:
    """Arguments for us, and those after the first `--`, which are PhotoCraft's."""
    argv = list(argv)
    if "--" in argv:
        at = argv.index("--")
        return argv[:at], argv[at + 1 :]
    return argv, []


def cmd_launch(args: argparse.Namespace, passthrough: list[str], environ: Mapping[str, str]) -> int:
    try:
        started = session_module.launch(passthrough, environ)
    except (session_module.NotLaunched, ControlError) as error:
        if not args.json:
            raise
        print(json.dumps({"error": str(error)}), flush=True)
        return EXIT_FAILED
    if args.json:
        print(json.dumps({"pid": started.pid, "port": started.port}), flush=True)
        return 0
    print(f"PhotoCraft is running (pid {started.pid}) with its control channel on port {started.port}.")
    print('Select an area in it, then run: fugue-photocraft fill --prompt "..."')
    return 0


def cmd_status(args: argparse.Namespace, environ: Mapping[str, str]) -> int:
    report = status_module.probe(environ)
    print(json.dumps(report) if args.json else status_module.sentence(report), flush=True)
    return 0


def cmd_fill(args: argparse.Namespace, environ: Mapping[str, str]) -> int:
    events = JsonLines() if args.json else None
    try:
        started = session_module.load(environ)
        fugue = Fugue(fugue_module.locate(environ))
    except (session_module.NotLaunched, FugueError) as error:
        return _failed_before_the_job(error, events)
    previous = {sig: signal.signal(sig, lambda *_: fugue.cancel()) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        job = _fill(started, ACTIONS["fill"], args, fugue, environ, events)
    except ControlError as error:
        return _failed_before_the_job(error, events)
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    return report_json(job, events) if events else report(job)


def _failed_before_the_job(error: Exception, events: Callable[[Mapping[str, Any]], None] | None) -> int:
    """The job could not even start (no PhotoCraft to talk to, no Fugue): the same ending a failed job has."""
    if events:
        events({"event": "failed", "reason": str(error), "saved_to": None})
    else:
        say(str(error))
    return EXIT_FAILED


def _fill(
    started: session_module.Session,
    action: Action,
    args: argparse.Namespace,
    fugue: Fugue,
    environ: Mapping[str, str],
    events: Callable[[Mapping[str, Any]], None] | None,
) -> Job:
    with ControlClient.connect_with_token_file(started.port, started.token_path) as client:
        setup = Setup(
            pc=PhotoCraft(client),
            fugue=fugue,
            exchange=started.exchange_path,
            results=session_module.results_dir(environ),
            say=say,
        )
        if events:
            setup.on_state = lambda state: _state_event(state, events)
            setup.previews = Previews(fugue, started.exchange_path, events)
        return run_job(action, Params(prompt=args.prompt, seed=args.seed), setup)


def _state_event(state: State, events: Callable[[Mapping[str, Any]], None]) -> None:
    if state in (State.HANDING_OUT, State.GENERATING, State.HANDING_BACK):
        events({"event": "state", "state": state.name.lower()})


def report(job: Job) -> int:
    t = job.timings
    if job.state is State.DONE:
        steps = ", ".join(f"{name} {seconds:.1f} s" for name, seconds in t.items())
        print(f"Done: one new layer with a mask. Undo once to remove it. ({steps})")
        return 0
    say(f"{job.state.value.capitalize()}: {job.reason}")
    return EXIT_CANCELLED if job.state is State.CANCELLED else EXIT_FAILED


def report_json(job: Job, events: Callable[[Mapping[str, Any]], None]) -> int:
    """The one ending line of a `fill --json`, and the exit code."""
    if job.state is State.DONE:
        events(
            {"event": "done", "layer": job.layer, "seconds": {k: job.timings.get(k) for k in ("out", "fugue", "back")}}
        )
        return 0
    if job.state is State.CANCELLED:
        events({"event": "cancelled"})
        return EXIT_CANCELLED
    events({"event": "failed", "reason": job.reason, "saved_to": job.saved_to})
    return EXIT_FAILED


def main(argv: Sequence[str] | None = None) -> int:
    ours, passthrough = split_passthrough(sys.argv[1:] if argv is None else argv)
    args = build_parser().parse_args(ours)
    environ = os.environ
    try:
        if args.command == "launch":
            return cmd_launch(args, passthrough, environ)
        if passthrough:
            say("Nothing can follow -- except for launch.")
            return 2
        if args.command == "status":
            return cmd_status(args, environ)
        return cmd_fill(args, environ)
    except (session_module.NotLaunched, ControlError, FugueError) as error:
        say(str(error))
        return EXIT_FAILED


if __name__ == "__main__":
    sys.exit(main())
