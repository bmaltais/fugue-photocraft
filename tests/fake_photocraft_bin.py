"""A fake `photocraft` executable: records its arguments and serves the fake control channel on the asked port."""

from __future__ import annotations

import stat
import sys
from pathlib import Path

SCRIPT = """\
#!{python}
import json, os, sys, time
from pathlib import Path
sys.path.insert(0, {tests!r})
from fake_photocraft import FakePhotoCraft
args = sys.argv[1:]
Path({home!r}, "args.json").write_text(json.dumps(args))
if os.environ.get("FAKE_PC_EXIT"):
    sys.exit(int(os.environ["FAKE_PC_EXIT"]))
port = int(args[args.index("--control") + 1])
token = Path(args[args.index("--control-token-file") + 1]).read_text().strip()
root = Path(args[args.index("--automation-write-root") + 1])
FakePhotoCraft(root, port=port, token=token, version=os.environ.get("FAKE_PC_VERSION", "0.23.1"))
time.sleep(120)
"""


def make(home: Path) -> Path:
    home.mkdir(parents=True, exist_ok=True)
    path = home / "photocraft"
    path.write_text(SCRIPT.format(python=sys.executable, tests=str(Path(__file__).parent), home=str(home)))
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path
