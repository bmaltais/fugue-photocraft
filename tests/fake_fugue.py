"""A fake `fugue` command for the tests: records its arguments and answers --json as the real one does.

`home/mode` picks what `canvas act` does: ok, model_missing, slow, or previews (it writes `home/frames` preview frames
over one file, each with the events and stderr line the real one gives, and `runs list` and `runs events` show them;
`home/quiet` leaves the events out).

`--count N` is Fugue's Count N: N runs (run-1 to run-N, seeds `--seed` + n or 100 + n), "Fill 1 (n of N)" layers, and
with previews each variation's frames come under "[n of N] ". `canvas layer set` and a PNG export work too.

The logic is `handle`, one function from arguments to (exit code, stdout). The script `make` writes is a shim around
it, so a test can run the real process (the subprocess path, signals and all) or call `handle` in process
(inprocess_fugue.FakeFugue) and get the same answers.
"""

from __future__ import annotations

import json
import signal
import stat
import sys
import time
from collections.abc import Callable
from pathlib import Path


class _Reply(Exception):
    def __init__(self, code: int, body: dict) -> None:
        self.code, self.body = code, body


def _reply(data: dict) -> None:
    raise _Reply(0, {"ok": True, "data": data})


def _fail(code: str, message: str, hint: str | None = None) -> None:
    error = {"code": code, "message": message}
    if hint:
        error["hint"] = hint
    raise _Reply(1, {"ok": False, "errors": [error]})


def handle(
    home: Path,
    args: list[str],
    *,
    stderr: Callable[[str], None] = lambda line: None,
    pause: Callable[[float], None] = time.sleep,
    wait_for_cancel: Callable[[], None] | None = None,
) -> tuple[int, str]:
    """What `fugue <args>` does: its exit code and its stdout. Progress lines go to `stderr`, one call each.

    `pause` is how a frame waits for a reader to take its copy (in process the reader runs inside `stderr`, so none is
    needed); `wait_for_cancel` is what `home/mode` = slow does, which only a real process can (signals).
    """
    with (home / "calls.jsonl").open("a") as log:
        log.write(json.dumps(args) + "\n")
    try:
        _dispatch(home, args, stderr, pause, wait_for_cancel)
    except _Reply as done:
        return done.code, json.dumps(done.body)
    raise AssertionError("unreachable")


def _dispatch(home, args, stderr, pause, wait_for_cancel) -> None:
    mode = (home / "mode").read_text().strip() if (home / "mode").exists() else "ok"
    sub = args[1] if args[0] == "canvas" else args[0]
    if sub == "layer":
        sub = "layer " + args[2]
    if sub == "import":
        _reply({"canvas": "canvas-1", "width": 1, "height": 1})
    elif sub == "new":  # a blank canvas, as Create's layer and new image are made on
        _reply({"canvas": "canvas-1"})
    elif sub == "runs":
        events = home / "events.jsonl"
        lines = [json.loads(line) for line in events.read_text().splitlines()] if events.exists() else []
        runs = sorted({line["run"] for line in lines})
        if args[1] == "list":
            _reply({"runs": [{"id": run, "status": "running"} for run in reversed(runs)]})  # newest first, as Fugue's
        if args[1] == "events" and args[2] in runs:
            _reply({"events": [line for line in lines if line["run"] == args[2]]})
        _fail("not_found", "no such run")
    elif sub == "act":
        _act(home, args, mode, stderr, pause, wait_for_cancel)
    elif sub == "layer rename":
        _reply({"canvas": args[3]})
    elif sub == "layer set":
        if (home / "layer_set_error").exists():
            _fail("usage", "no such layer")
        _reply({"canvas": args[3]})
    elif sub == "rm":
        if (home / "rm_mode").exists() and (home / "rm_mode").read_text().strip() == "old":
            _fail("usage", "Unknown command: canvas rm")
        _reply({"canvas": args[2]})
    elif sub == "export":
        Path(args[3]).write_bytes(b"png" if args[3].endswith(".png") else b"psd")
        _reply({"path": args[3]})
    _fail("usage", "unexpected " + " ".join(args))


def _act(home, args, mode, stderr, pause, wait_for_cancel) -> None:
    count = int(args[args.index("--count") + 1]) if "--count" in args else 1
    seed = int(args[args.index("--seed") + 1]) if "--seed" in args else None
    if mode == "previews":
        frames = int((home / "frames").read_text()) if (home / "frames").exists() else 4
        for n in range(1, count + 1):
            path = home / (f"run-{n}-preview.png")
            prefix = f"[{n} of {count}] " if count > 1 else ""
            for k in range(1, frames + 1):
                path.write_bytes(((f"run {n} " if count > 1 else "") + f"frame {k}").encode())
                with (home / "events.jsonl").open("a") as log:  # no `home/quiet`: Fugue wrote its events
                    image = {"format": "png", "path": str(path)}
                    for event in (
                        ()
                        if (home / "quiet").exists()
                        else (
                            {"event": "node.preview", "node": "sample", "run": f"run-{n}", "image": image},
                            {"event": "node.progress", "node": "sample", "run": f"run-{n}", "value": k / frames},
                        )
                    ):
                        log.write(json.dumps(event) + "\n")
                stderr(prefix + "sample preview frame")
                pause(0.3)  # long enough for a reader to take its copy before the next frame replaces the file
        (home / "events.jsonl").unlink(missing_ok=True)
    if mode == "nothing_matched":  # a select action that found nothing, as Fugue says it
        _fail(
            "selection_nothing",
            "Nothing matched “a giraffe”. Try fewer words. (0 of 1 run(s) finished.)",
            "Nothing to segment. Give at least one Include point, or a Box. (prompt_missing)",
        )
    if mode == "model_missing":
        _fail("model_missing", "The model flux-2-klein is not on this machine.", "Run fugue model get generative-fill")
    if mode == "slow":
        assert wait_for_cancel is not None, "mode slow needs the real process: mark the test real_fugue"
        wait_for_cancel()
    if (home / "act_error").exists():
        _fail(*json.loads((home / "act_error").read_text()))
    if args[3] in ("select-words", "select-subject") or "--selection-out" in args:
        # a select action (an own one too): no layer, the selection's hash and, if asked, a file
        if "--selection-out" in args:
            Path(args[args.index("--selection-out") + 1]).write_bytes(b"mask")
        out = {"canvas": args[2], "status": "ok", "layers": [], "selection": "sha256:" + "ab" * 32}
        if "--selection-out" in args:
            out["selection_file"] = args[args.index("--selection-out") + 1]
        _reply(out)
    base = "Create" if args[3] == "create-layer" else "Fill 1"
    made = {"canvas": args[2], "status": "ok", "layers": [{"name": base, "visible": True}]}
    if count > 1:
        made["layers"] = [{"name": f"{base} ({n} of {count})", "visible": n == 1} for n in range(1, count + 1)]
        first = seed if seed is not None else 100
        made["runs"] = [{"run": f"run-{n}", "seed": first + n - 1} for n in range(1, count + 1)]
    if args[3] in ("upscale", "upscale-best-detail"):
        made["canvases"] = ["canvas-2"]
    if args[3] == "create":  # a canvas for each run, and no layer on the one it ran on
        made["canvases"] = [f"canvas-{n + 1}" for n in range(1, count + 1)]
        made["layers"] = []
    _reply(made)


def main(home: Path, args: list[str]) -> int:
    """The process: `handle`, with real stderr, real pauses, and SIGINT for a cancel."""

    def wait_for_cancel() -> None:
        def stop(*_):
            (home / "interrupted").write_text("yes")
            print(json.dumps({"ok": False, "errors": [{"code": "cancelled", "message": "Cancelled."}]}))
            sys.exit(1)

        signal.signal(signal.SIGINT, stop)
        (home / "started").write_text("yes")
        time.sleep(30)

    code, out = handle(
        home, args, stderr=lambda line: print(line, file=sys.stderr, flush=True), wait_for_cancel=wait_for_cancel
    )
    print(out)
    return code


SCRIPT = """\
#!{python}
import sys
from pathlib import Path
sys.path.insert(0, {tests!r})
import fake_fugue
sys.exit(fake_fugue.main(Path({home!r}), sys.argv[1:]))
"""


def make(home: Path) -> Path:
    """Write the fake into `home` and return its path. `home/mode` picks ok, model_missing or slow.

    `home/rm_mode` = old makes `canvas rm` a usage error, as an older Fugue does."""
    home.mkdir(parents=True, exist_ok=True)
    path = home / "fugue"
    path.write_text(SCRIPT.format(python=sys.executable, home=str(home), tests=str(Path(__file__).parent)))
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def calls(home: Path) -> list[list[str]]:
    log = home / "calls.jsonl"
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
