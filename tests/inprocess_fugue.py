"""Fugue as the tests use it most: the companion's own `Fugue`, with the fake's answers called in process.

`run` and the `_capture` that `query` and `remove_canvas` go through are the seam: they call `fake_fugue.handle`
instead of starting a process, so everything else (reply parsing, the progress lines, the kept-canvas notes) is the
real code. A test that is about the process itself (signals, stderr streaming) uses the script and is marked
`real_fugue`.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import fake_fugue

from fugue_photocraft.fugue import Cancelled, Fugue


class FakeFugue(Fugue):
    """A drop-in `Fugue(binary)`: the fake's home is the folder the fake script sits in."""

    def __init__(self, binary: str, *, echo: Callable[[str], None] | None = None) -> None:
        super().__init__(binary, echo=echo)
        self.home = Path(binary).parent

    def run(self, args: list[str], on_line: Callable[[str], None] | None = None) -> dict[str, Any]:
        if self.cancelled:
            raise Cancelled
        tail: list[str] = []

        def progress(line: str) -> None:
            tail.append(line)
            del tail[:-5]
            self._echo(line)
            if on_line:
                on_line(line)

        code, out = fake_fugue.handle(self.home, [*args, "--json"], stderr=progress, pause=lambda seconds: None)
        return self._data(out, code, tail)

    def _capture(self, args: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
        code, out = fake_fugue.handle(self.home, [*args, "--json"])
        return subprocess.CompletedProcess(args, code, out, "")
