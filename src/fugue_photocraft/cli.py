"""The command line: `launch`, `status`, `actions`, `run ACTION` and `fill --prompt TEXT` (a name for `run fill`),
for a job that made variations `pick`, `keep` and `discard`, each with `--json` for a program that reads them, and
`doors`, which keeps Fugue's rows in PhotoCraft's Filter menu and says which one is picked.

With `--json` the one thing on stdout is JSON: an object for `status` and `launch`, a list for `actions`, one object
per line for `run`, `fill` and `doors`, one object for `pick`, `keep` and `discard`. What a person would read goes to
stderr as before.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import queue
import signal
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from . import doors as doors_module
from . import fugue as fugue_module
from . import session as session_module
from . import status as status_module
from .actions import ACTIONS, NEEDS, WORKFLOW, WORKFLOW_RESULTS, Action, Params, Placement, workflow
from .control import CallRefused, ControlError
from .fugue import Fugue, FugueError
from .job import Job, State
from .photocraft import PhotoCraft
from .pipeline import Setup, run_job
from .previews import Previews
from .results import RESULTS, Handed
from .variations import FAILED, Declined, Store, Variations

EXIT_FAILED = 1
EXIT_CANCELLED = 130
# Seconds between two looks for a picked door: often while the person works in PhotoCraft, less once it has been
# quiet a while. Each look costs PhotoCraft a frame (measured 2026-12-08 on 0.24.3, hardware-drawn window: 6.7% of a
# core at 0.25 s, 1.9% at 1 s, 0.2% with no look).
DOORS_POLL = 0.25
DOORS_QUIET_POLL = 1.0
DOORS_QUIET_AFTER = 5.0
DOORS_RETRY = 2.0  # seconds before looking for PhotoCraft again
COUNT_HELP = "how many variations to make, 1 to 4 for an action that can (default 1): one group of layers, one undo"


def say(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


class JsonLines:
    """Writes one JSON object per line to stdout, flushed, from any thread. A reader that has gone is not an error."""

    def __init__(self) -> None:
        self._lock = threading.Lock()

    def __call__(self, event: Mapping[str, Any]) -> None:
        with self._lock, contextlib.suppress(BrokenPipeError):
            print(json.dumps(event), flush=True)


def name_value(text: str) -> tuple[str, str]:
    name, equals, value = text.partition("=")
    if not equals or not name:
        raise argparse.ArgumentTypeError(f"{text!r} is not NAME=VALUE")
    return name, value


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
    doors = commands.add_parser(
        "doors",
        help="put Fugue's rows in PhotoCraft's Filter > Plug-ins and say which one is picked, until stdin ends",
        description="Install Fugue's rows in PhotoCraft's Filter > Plug-ins, on every connection, and print one line "
        'per pick: {"event": "door", "door": KEY}, KEY being `panel` or an action. Its history step is deleted. '
        'Lines on stdin of the form {"notice": {"title": TEXT, "tone": good|bad|...}} become PhotoCraft toasts. '
        "When stdin ends (or on SIGTERM) the rows are removed.",
    )
    doors.add_argument("--json", action="store_true", help="one JSON object per line on stdout (the only output)")
    actions = commands.add_parser("actions", help="list the actions: what each needs and what it makes")
    run = commands.add_parser(
        "run",
        help="run an action on the active document",
        description="Run an action on the active document, with the selection where the action takes one. "
        "`fugue-photocraft actions` lists the actions and their inputs.",
    )
    run.add_argument("action", choices=list(ACTIONS), help="what to run")
    run.add_argument("--prompt", help="what to draw (for an action that takes a prompt)")
    run.add_argument("--seed", type=int, help="the random seed (default: Fugue picks one)")
    run.add_argument("--count", type=int, default=1, help=COUNT_HELP)
    run.add_argument(
        "--input", action="append", default=[], type=name_value, metavar="NAME=VALUE", help="an input of the action"
    )
    run.add_argument(
        "--document",
        metavar="INDEX:NAME",
        help="the document a door was picked in, as its `door` event names it: refused unless it is the active one",
    )
    add_placement(run)
    own = run.add_argument_group("run workflow", "one of the person's own Fugue workflows, as Fugue's panel offers it")
    own.add_argument("--fugue-action", metavar="ID", help="the workflow to run, an id from `fugue canvas actions`")
    own.add_argument("--result", choices=WORKFLOW_RESULTS, help="what the workflow makes in PhotoCraft")
    own.add_argument("--selection", choices=NEEDS, help="what the workflow asks of the selection")
    own.add_argument("--title", help="its name: of the group its variations land in, and of a document it makes")
    own.add_argument(
        "--set",
        action="append",
        default=[],
        type=name_value,
        metavar="KEY=VALUE",
        help="an input of the workflow, passed to `fugue canvas act --set` as it is",
    )
    fill = commands.add_parser("fill", help="fill the active document's selection from a prompt (`run fill`)")
    fill.add_argument("--prompt", help="what to draw in the selection; left out, Fugue fills it from what is around it")
    fill.add_argument("--seed", type=int, help="the random seed (default: Fugue picks one)")
    fill.add_argument("--count", type=int, default=1, help=COUNT_HELP)
    add_placement(fill)
    pick = commands.add_parser(
        "pick",
        help="show one variation of a job and hide the others",
        description="Show variation INDEX of a job that made variations, and hide the others. Works while the "
        "document is as the job left it.",
    )
    pick.add_argument("job", help="the job's name, from its `done` line")
    pick.add_argument("index", type=int, help="the variation to show, from 1")
    keep = commands.add_parser(
        "keep",
        help="keep one variation of a job as a layer of its own, or keep all",
        description="Keep variation WHICH of a job that made variations: the others go, and the one stays as a plain "
        "masked layer, in one history step from before the job. `all` leaves the group as it is. Works while the "
        "document is as the job left it.",
    )
    keep.add_argument("job", help="the job's name, from its `done` line")
    keep.add_argument("which", nargs="?", default="all", help="a variation from 1, or all (the default)")
    discard = commands.add_parser(
        "discard",
        help="undo a job that made variations",
        description="Take back everything a job that made variations did. Works while the document is as the job "
        "left it.",
    )
    discard.add_argument("job", help="the job's name, from its `done` line")
    for command in (launch, status, actions, run, fill, pick, keep, discard):
        command.add_argument("--json", action="store_true", help="print JSON for a program to read, not text")
    return parser


def add_placement(command: argparse.ArgumentParser) -> None:
    """Where Fugue runs it, and the yes to what that asks: Fugue's own flags, `fugue canvas act --help`."""
    command.add_argument("--on", help="where it runs: `local`, `auto`, or the name of a paired host or RunPod instance")
    command.add_argument("--provider", help="run it on this cloud service (it must be able to run the whole action)")
    command.add_argument(
        "--allow-remote",
        action="append",
        default=[],
        metavar="NAME",
        help="send pictures to this service, this run only",
    )
    command.add_argument(
        "--over-budget",
        action="append",
        default=[],
        metavar="NAME",
        help="go past this service's budget, this run only",
    )
    command.add_argument(
        "--fetch-missing", action="store_true", help="a host that lacks the models gets them from their sources first"
    )
    command.add_argument(
        "--use-host-files",
        action="store_true",
        help="a host uses its own file of a model's name and another size, this run only",
    )


def split_passthrough(argv: Sequence[str]) -> tuple[list[str], list[str]]:
    """Arguments for us, and those after the first `--`, which are PhotoCraft's."""
    argv = list(argv)
    if "--" in argv:
        at = argv.index("--")
        return argv[:at], argv[at + 1 :]
    return argv, []


def cmd_launch(args: argparse.Namespace, passthrough: list[str], environ: Mapping[str, str]) -> int:
    try:
        binary = session_module.photocraft_binary(environ)
        started = session_module.launch(passthrough, environ, binary)
    except (session_module.NotLaunched, ControlError) as error:
        if not args.json:
            raise
        print(json.dumps({"error": str(error)}), flush=True)
        return EXIT_FAILED
    if args.json:
        print(json.dumps({"pid": started.pid, "port": started.port, "binary": binary.as_json()}), flush=True)
        return 0
    print(f"Started {binary.path} ({binary.source}).")
    print(f"PhotoCraft is running (pid {started.pid}) with its control channel on port {started.port}.")
    print('Select an area in it, then run: fugue-photocraft fill --prompt "..."')
    return 0


def cmd_status(args: argparse.Namespace, environ: Mapping[str, str]) -> int:
    report = status_module.probe(environ)
    print(json.dumps(report) if args.json else status_module.sentence(report), flush=True)
    return 0


def cmd_doors(environ: Mapping[str, str]) -> int:
    """The `doors` loop. PhotoCraft may come and go: each connection installs the rows again, since PhotoCraft keeps
    them only while it runs. Notices wait for a connection; the last one is posted before the end."""
    out = JsonLines()
    notices: queue.Queue[dict[str, Any]] = queue.Queue()
    ended = threading.Event()

    def read_stdin() -> None:
        for line in sys.stdin:
            try:
                notices.put(dict(json.loads(line)["notice"]))
            except (ValueError, KeyError, TypeError):
                out({"event": "problem", "message": f"not a notice: {line.strip()[:200]}"})
        ended.set()

    threading.Thread(target=read_stdin, daemon=True).start()
    signal.signal(signal.SIGTERM, lambda *_: ended.set())
    client = None
    watcher = None
    try:
        while True:
            try:
                if client is None:
                    client = session_module.connect(session_module.find(environ), timeout=10)
                    doors_module.install(client)
                    watcher = doors_module.Watcher(client)
                    out({"event": "ready", "doors": [door.key for door in doors_module.DOORS]})
                while not notices.empty():
                    note = notices.get()
                    with contextlib.suppress(CallRefused):  # a PhotoCraft without notices (0.23.1): the link is fine
                        doors_module.notice(client, str(note["title"]), str(note.get("tone", "neutral")))
                if ended.is_set():
                    break
                assert watcher is not None
                pick = watcher.poll()
                if pick is not None:
                    out({"event": "door", "door": pick.door.key, "document": pick.document})
            except (session_module.NotLaunched, ControlError, OSError) as error:
                if client is not None:
                    client.close()
                    client = None
                    out({"event": "lost", "message": str(error)})
                if ended.wait(DOORS_RETRY):
                    break
                continue
            assert watcher is not None
            quiet = time.monotonic() - watcher.changed_at > DOORS_QUIET_AFTER
            ended.wait(DOORS_QUIET_POLL if quiet else DOORS_POLL)
    except KeyboardInterrupt:
        pass
    if client is not None:
        with contextlib.suppress(ControlError, OSError):
            doors_module.remove(client)
        client.close()
    return 0


def cmd_actions(args: argparse.Namespace) -> int:
    if args.json:
        print(json.dumps([action.as_json() for action in ACTIONS.values()]), flush=True)
        return 0
    for action in ACTIONS.values():
        if action.name == WORKFLOW:
            print(
                f"{WORKFLOW}: one of your own Fugue workflows; --fugue-action ID --result {'|'.join(WORKFLOW_RESULTS)} "
                f"--selection {'|'.join(NEEDS)} --title NAME [--set KEY=VALUE]..."
            )
            continue
        needs = [f"selection {action.selection}", f"prompt {action.prompt}"]
        needs += [
            f"{item.name} ({f'{item.bounds[0]} to {item.bounds[1]}' if item.bounds else '/'.join(item.choices)}, "
            f"default {item.default})"
            for item in action.inputs
        ]
        print(f"{action.name}: {action.result}; " + ", ".join(needs))
    return 0


WORKFLOW_FLAGS = ("fugue_action", "result", "selection", "title")


def workflow_problem(args: argparse.Namespace) -> str | None:
    """Why `run`'s workflow flags do not stand, in words, or None."""
    if getattr(args, "action", None) != WORKFLOW:
        if any(getattr(args, flag, None) for flag in (*WORKFLOW_FLAGS, "set")):
            return "--fugue-action, --result, --selection, --title and --set are for `run workflow` only."
        return None
    missing = [f"--{flag.replace('_', '-')}" for flag in WORKFLOW_FLAGS if not (getattr(args, flag) or "").strip()]
    if missing:
        return f"`run workflow` needs {', '.join(missing)}."
    return None


def action_of(args: argparse.Namespace) -> Action:
    """The row to run, or for `run workflow` the Action its flags describe."""
    name = getattr(args, "action", "fill")
    if name != WORKFLOW:
        return ACTIONS[name]
    return workflow(args.fugue_action, args.result, args.selection, args.title.strip(), tuple(args.set))


def cmd_run(args: argparse.Namespace, environ: Mapping[str, str]) -> int:
    action = action_of(args)
    params = Params(
        prompt=args.prompt,
        seed=args.seed,
        inputs=dict(getattr(args, "input", [])),
        count=getattr(args, "count", 1),
        placement=Placement(
            on=args.on,
            provider=args.provider,
            allow_remote=tuple(args.allow_remote),
            over_budget=tuple(args.over_budget),
            fetch_missing=args.fetch_missing,
            use_host_files=args.use_host_files,
        ),
        document=getattr(args, "document", None),
    )
    events = JsonLines() if args.json else None
    try:
        started = session_module.find(environ)
        fugue = Fugue(fugue_module.locate(environ))
    except (session_module.NotLaunched, FugueError) as error:
        return _failed_before_the_job(error, events)
    previous = {sig: signal.signal(sig, lambda *_: fugue.cancel()) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        job = _run(started, action, params, fugue, environ, events)
    except ControlError as error:
        return _failed_before_the_job(error, events)
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    return report_json(job, events) if events else report(job, action, params)


def _failed_before_the_job(error: Exception, events: Callable[[Mapping[str, Any]], None] | None) -> int:
    """The job could not even start (no PhotoCraft to talk to, no Fugue): the same ending a failed job has."""
    if events:
        events({"event": "failed", "reason": str(error), "saved_to": None})
    else:
        say(str(error))
    return EXIT_FAILED


def _run(
    started: session_module.Session,
    action: Action,
    params: Params,
    fugue: Fugue,
    environ: Mapping[str, str],
    events: Callable[[Mapping[str, Any]], None] | None,
) -> Job:
    with session_module.connect(started) as client:
        hand = session_module.hand_over(started, client, environ)
        setup = Setup(
            pc=PhotoCraft(client, hand.subdir),
            fugue=fugue,
            exchange=hand.out,
            back=hand.back,
            results=session_module.results_dir(environ),
            say=say,
            store=_store(environ),
        )
        if events:
            setup.on_state = lambda state: _state_event(state, events)
            setup.previews = Previews(fugue, hand.back, events)
        try:
            return run_job(action, params, setup)
        finally:
            hand.tidy()


def _store(environ: Mapping[str, str]) -> Store:
    return Store(session_module.jobs_dir(environ), session_module.variations_dir(environ))


def _state_event(state: State, events: Callable[[Mapping[str, Any]], None]) -> None:
    if state in (State.HANDING_OUT, State.GENERATING, State.HANDING_BACK):
        events({"event": "state", "state": state.name.lower()})


def report(job: Job, action: Action, params: Params) -> int:
    if job.state is State.DONE:
        steps = ", ".join(f"{name} {seconds:.1f} s" for name, seconds in job.timings.items())
        if job.variations:
            print(variations_sentence(job) + f" ({steps})")
        else:
            result = RESULTS[action.result_for(params)]
            handed = Handed(
                job.layer, job.document, tuple(job.documents), selected=job.selected, hid_picture=action.hides_picture
            )
            print(f"{result.done(handed)} ({steps})")
        return 0
    say(f"{job.state.value.capitalize()}: {job.reason}")
    return EXIT_CANCELLED if job.state is State.CANCELLED else EXIT_FAILED


def variations_sentence(job: Job) -> str:
    count = len(job.variations)
    seeds = ", ".join(str(each["seed"]) for each in job.variations if each["seed"] is not None)
    return (
        f'Done: {count} variations in one group, "{job.layer}", variation 1 shown (seeds {seeds}). Undo once removes '
        f"them all. Job {job.id}: `fugue-photocraft pick {job.id} N` shows another, `keep {job.id} N` keeps only "
        f"that one, `keep {job.id} all` keeps them all and `discard {job.id}` takes them back."
    )


def report_json(job: Job, events: Callable[[Mapping[str, Any]], None]) -> int:
    """The one ending line of a `run --json`, and the exit code."""
    if job.state is State.DONE:
        seconds = {k: job.timings.get(k) for k in ("out", "fugue", "back")}
        done: dict[str, Any] = {"event": "done", "layer": job.layer, "document": job.document, "seconds": seconds}
        if job.variations:
            done.update(job=job.id, visible=job.visible, variations=job.variations)
        if job.documents:  # variations that are a document each
            done["documents"] = job.documents
        if job.selected:  # a select action: the result is the document's selection, no layer and no document
            done["selection"] = True
        events(done)
        return 0
    if job.state is State.CANCELLED:
        events({"event": "cancelled"})
        return EXIT_CANCELLED
    events({"event": "failed", "reason": job.reason, "saved_to": job.saved_to, "code": job.code})
    return EXIT_FAILED


def cmd_variation(args: argparse.Namespace, environ: Mapping[str, str]) -> int:
    """`pick`, `keep` and `discard`: one answer, a line of JSON or a sentence. 0 done, 1 refused."""
    which: int | None = None
    try:
        if args.command == "keep" and args.which != "all":
            try:
                which = int(args.which)
            except ValueError:
                raise Declined(
                    f'Keep which variation? Give its number from 1, or "all", not "{args.which}".', "bad_index"
                ) from None
        with session_module.connect(started := session_module.find(environ)) as client:
            hand = session_module.hand_over(started, client, environ)
            try:
                commands = Variations(PhotoCraft(client, hand.subdir), _store(environ), hand.back)
                if args.command == "pick":
                    answer = commands.pick(args.job, args.index)
                elif args.command == "keep":
                    answer = commands.keep(args.job, which)
                else:
                    answer = commands.discard(args.job)
            finally:
                hand.tidy()
    except (Declined, session_module.NotLaunched, ControlError) as error:
        reason = str(error)
        code = error.code if isinstance(error, Declined) else FAILED
        if args.json:
            print(json.dumps({"event": "failed", "reason": reason, "code": code}), flush=True)
        else:
            say(reason)
        return EXIT_FAILED
    print(json.dumps(answer) if args.json else variation_sentence(answer), flush=True)
    return 0


def variation_sentence(answer: Mapping[str, Any]) -> str:
    if answer["event"] == "picked":
        return f"Variation {answer['visible']} is shown; the others are hidden."
    if answer["event"] == "discarded":
        return "Done: the variations are gone and the document is as it was before the fill."
    kept = answer["kept"]
    if len(kept) > 1:
        return f'Done: all {len(kept)} variations stay in the group "{answer["layer"]}".'
    return (
        f'Done: variation {kept[0]} is kept as the layer "{answer["layer"]}"; the others are gone. '
        "Undo once removes it."
    )


def main(argv: Sequence[str] | None = None) -> int:
    ours, passthrough = split_passthrough(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    args = parser.parse_args(ours)
    if args.command == "run" and (why := workflow_problem(args)):
        parser.error(why)
    environ = os.environ
    try:
        if args.command == "launch":
            return cmd_launch(args, passthrough, environ)
        if passthrough:
            say("Nothing can follow -- except for launch.")
            return 2
        if args.command == "status":
            return cmd_status(args, environ)
        if args.command == "actions":
            return cmd_actions(args)
        if args.command == "doors":
            return cmd_doors(environ)
        if args.command in ("pick", "keep", "discard"):
            return cmd_variation(args, environ)
        return cmd_run(args, environ)
    except (session_module.NotLaunched, ControlError, FugueError) as error:
        say(str(error))
        return EXIT_FAILED


if __name__ == "__main__":
    sys.exit(main())
