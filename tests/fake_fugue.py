"""A fake `fugue` command for the tests: records its arguments and answers --json as the real one does.

`home/mode` picks what `canvas act` does: ok, model_missing, slow, or previews (it writes `home/frames` preview frames
over one file, each with the events and stderr line the real one gives, and `runs list` and `runs events` show them;
`home/quiet` leaves the events out).

`--count N` is Fugue's Count N: N runs (run-1 to run-N, seeds `--seed` + n or 100 + n), "Fill 1 (n of N)" layers, and
with previews each variation's frames come under "[n of N] ". `canvas layer set` and a PNG export work too.
"""

from __future__ import annotations

import json
import stat
import sys
from pathlib import Path

SCRIPT = """\
#!{python}
import json, os, signal, sys, time
from pathlib import Path
home = Path({home!r})
args = sys.argv[1:]
with (home / "calls.jsonl").open("a") as log:
    log.write(json.dumps(args) + "\\n")
mode = (home / "mode").read_text().strip() if (home / "mode").exists() else "ok"
sub = args[1] if args[0] == "canvas" else args[0]
if sub == "layer":
    sub = "layer " + args[2]

def reply(data):
    print(json.dumps({{"ok": True, "data": data}}))
    sys.exit(0)

def fail(code, message, hint=None):
    error = {{"code": code, "message": message}}
    if hint:
        error["hint"] = hint
    print(json.dumps({{"ok": False, "errors": [error]}}))
    sys.exit(1)

if sub == "import":
    reply({{"canvas": "canvas-1", "width": 1, "height": 1}})
elif sub == "runs":
    events = home / "events.jsonl"
    lines = [json.loads(line) for line in events.read_text().splitlines()] if events.exists() else []
    runs = sorted({{line["run"] for line in lines}})
    if args[1] == "list":
        reply({{"runs": [{{"id": run, "status": "running"}} for run in reversed(runs)]}})  # newest first, as Fugue's
    if args[1] == "events" and args[2] in runs:
        reply({{"events": [line for line in lines if line["run"] == args[2]]}})
    fail("not_found", "no such run")
elif sub == "act":
    count = int(args[args.index("--count") + 1]) if "--count" in args else 1
    seed = int(args[args.index("--seed") + 1]) if "--seed" in args else None
    if mode == "previews":
        frames = int((home / "frames").read_text()) if (home / "frames").exists() else 4
        for n in range(1, count + 1):
            path = home / ("run-%d-preview.png" % n)
            prefix = "[%d of %d] " % (n, count) if count > 1 else ""
            for k in range(1, frames + 1):
                path.write_bytes((("run %d " % n if count > 1 else "") + "frame %d" % k).encode())
                with (home / "events.jsonl").open("a") as log:  # no `home/quiet`: Fugue wrote its events
                    image = {{"format": "png", "path": str(path)}}
                    for event in () if (home / "quiet").exists() else (
                        {{"event": "node.preview", "node": "sample", "run": "run-%d" % n, "image": image}},
                        {{"event": "node.progress", "node": "sample", "run": "run-%d" % n, "value": k / frames}},
                    ):
                        log.write(json.dumps(event) + "\\n")
                print(prefix + "sample preview frame", file=sys.stderr, flush=True)
                time.sleep(0.3)  # long enough for a reader to take its copy before the next frame replaces the file
        (home / "events.jsonl").unlink(missing_ok=True)
    if mode == "model_missing":
        fail("model_missing", "The model flux-2-klein is not on this machine.", "Run fugue model get generative-fill")
    if mode == "slow":
        def stop(*_):
            (home / "interrupted").write_text("yes")
            fail("cancelled", "Cancelled.")
        signal.signal(signal.SIGINT, stop)
        (home / "started").write_text("yes")
        time.sleep(30)
    if (home / "act_error").exists():
        fail(*json.loads((home / "act_error").read_text()))
    made = {{"canvas": args[2], "status": "ok", "layers": [{{"name": "Fill 1", "visible": True}}]}}
    if count > 1:
        made["layers"] = [{{"name": "Fill 1 (%d of %d)" % (n, count), "visible": n == 1}} for n in range(1, count + 1)]
        first = seed if seed is not None else 100
        made["runs"] = [{{"run": "run-%d" % n, "seed": first + n - 1}} for n in range(1, count + 1)]
    if args[3] in ("upscale", "upscale-best-detail"):
        made["canvases"] = ["canvas-2"]
    reply(made)
elif sub == "layer rename":
    reply({{"canvas": args[3]}})
elif sub == "layer set":
    if (home / "layer_set_error").exists():
        fail("usage", "no such layer")
    reply({{"canvas": args[3]}})
elif sub == "rm":
    if (home / "rm_mode").exists() and (home / "rm_mode").read_text().strip() == "old":
        fail("usage", "Unknown command: canvas rm")
    reply({{"canvas": args[2]}})
elif sub == "export":
    Path(args[3]).write_bytes(b"png" if args[3].endswith(".png") else b"psd")
    reply({{"path": args[3]}})
fail("usage", "unexpected " + " ".join(args))
"""


def make(home: Path) -> Path:
    """Write the fake into `home` and return its path. `home/mode` picks ok, model_missing or slow.

    `home/rm_mode` = old makes `canvas rm` a usage error, as an older Fugue does."""
    home.mkdir(parents=True, exist_ok=True)
    path = home / "fugue"
    path.write_text(SCRIPT.format(python=sys.executable, home=str(home)))
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def calls(home: Path) -> list[list[str]]:
    log = home / "calls.jsonl"
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
