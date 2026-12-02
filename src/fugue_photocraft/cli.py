"""The command line: `fugue-photocraft launch [-- photocraft args]` and `fugue-photocraft fill --prompt TEXT`."""

from __future__ import annotations

import argparse
import os
import signal
import sys
from collections.abc import Mapping, Sequence

from . import fugue as fugue_module
from . import session as session_module
from .actions import ACTIONS, Action, Params
from .control import ControlClient, ControlError
from .fugue import Fugue, FugueError
from .job import Job, State
from .photocraft import PhotoCraft
from .pipeline import Setup, run_job

EXIT_FAILED = 1
EXIT_CANCELLED = 130


def say(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fugue-photocraft",
        description="Use Fugue from inside PhotoCraft: select an area, give a prompt, get one masked layer back.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser(
        "launch",
        help="start PhotoCraft with its control channel on (anything after -- goes to PhotoCraft)",
        description="Start PhotoCraft with its control channel on a free loopback port, a private token and an "
        "exchange folder, and record where `fill` finds them. Anything after -- is passed to PhotoCraft.",
    )
    fill = commands.add_parser("fill", help="fill the active document's selection from a prompt")
    fill.add_argument("--prompt", required=True, help="what to draw in the selection")
    fill.add_argument("--seed", type=int, help="the random seed (default: Fugue picks one)")
    return parser


def split_passthrough(argv: Sequence[str]) -> tuple[list[str], list[str]]:
    """Arguments for us, and those after the first `--`, which are PhotoCraft's."""
    argv = list(argv)
    if "--" in argv:
        at = argv.index("--")
        return argv[:at], argv[at + 1 :]
    return argv, []


def cmd_launch(passthrough: list[str], environ: Mapping[str, str]) -> int:
    started = session_module.launch(passthrough, environ)
    print(f"PhotoCraft is running (pid {started.pid}) with its control channel on port {started.port}.")
    print('Select an area in it, then run: fugue-photocraft fill --prompt "..."')
    return 0


def cmd_fill(args: argparse.Namespace, environ: Mapping[str, str]) -> int:
    action = ACTIONS["fill"]
    started = session_module.load(environ)
    binary = fugue_module.locate(environ)
    fugue = Fugue(binary)
    previous = {sig: signal.signal(sig, lambda *_: fugue.cancel()) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        job = _fill(started, action, args, fugue, environ)
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    return report(job)


def _fill(
    started: session_module.Session, action: Action, args: argparse.Namespace, fugue: Fugue, environ: Mapping[str, str]
) -> Job:
    with ControlClient.connect_with_token_file(started.port, started.token_path) as client:
        setup = Setup(
            pc=PhotoCraft(client),
            fugue=fugue,
            exchange=started.exchange_path,
            results=session_module.results_dir(environ),
            say=say,
        )
        return run_job(action, Params(prompt=args.prompt, seed=args.seed), setup)


def report(job: Job) -> int:
    t = job.timings
    if job.state is State.DONE:
        steps = ", ".join(f"{name} {seconds:.1f} s" for name, seconds in t.items())
        print(f"Done: one new layer with a mask. Undo once to remove it. ({steps})")
        return 0
    say(f"{job.state.value.capitalize()}: {job.reason}")
    return EXIT_CANCELLED if job.state is State.CANCELLED else EXIT_FAILED


def main(argv: Sequence[str] | None = None) -> int:
    ours, passthrough = split_passthrough(sys.argv[1:] if argv is None else argv)
    args = build_parser().parse_args(ours)
    environ = os.environ
    try:
        if args.command == "launch":
            return cmd_launch(passthrough, environ)
        if passthrough:
            say("Nothing can follow -- except for launch.")
            return 2
        return cmd_fill(args, environ)
    except (session_module.NotLaunched, ControlError, FugueError) as error:
        say(str(error))
        return EXIT_FAILED


if __name__ == "__main__":
    sys.exit(main())
