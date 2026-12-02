"""A fake `fugue` command for the tests: records its arguments and answers --json as the real one does."""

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
elif sub == "act":
    if mode == "model_missing":
        fail("model_missing", "The model flux-2-klein is not on this machine.", "Run fugue model get generative-fill")
    if mode == "slow":
        def stop(*_):
            (home / "interrupted").write_text("yes")
            fail("cancelled", "Cancelled.")
        signal.signal(signal.SIGINT, stop)
        (home / "started").write_text("yes")
        time.sleep(30)
    reply({{"canvas": "canvas-1", "status": "ok", "layers": [{{"name": "Fill 1", "visible": True}}]}})
elif sub == "rm":
    if (home / "rm_mode").exists() and (home / "rm_mode").read_text().strip() == "old":
        fail("usage", "Unknown command: canvas rm")
    reply({{"canvas": args[2]}})
elif sub == "export":
    Path(args[3]).write_bytes(b"psd")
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
