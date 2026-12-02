"""The sampling's preview frames, for a reader that cannot see Fugue's window.

`fugue canvas act --wait` says "<node> preview frame" on stderr and nothing more. The frame itself is one file in
the run's folder, written again for every frame, so a reader that opened it a moment late would see the next one.
Each frame is looked up in the run's events (`fugue runs events`) and copied to a file of its own in the exchange
folder. The events also give the sampler's progress right after the frame, which says how far along it is.

With Count N Fugue queues N runs at once and works through them in order, and its lines begin "[n of N] ". The frames
are then numbered within each variation, each variation's run is the nth of the new runs (their ids sort in the order
they were queued), and each event says which variation it is for.
"""

from __future__ import annotations

import contextlib
import math
import os
import re
import shutil
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .fugue import Fugue, FugueError

FRAME = re.compile(r"^(?:\[(\d+) of (\d+)\] )?(\S+) preview frame$")
LOOKS = (0.0, 0.1, 0.1, 0.2, 0.3)  # seconds to wait before each look: the event can trail the stderr line


class Previews:
    """Turns each "preview frame" line of one `canvas act` into a progress event with its own copy of the frame."""

    def __init__(self, fugue: Fugue, folder: Path, report: Callable[[dict[str, Any]], None]) -> None:
        self._fugue = fugue
        self._folder = folder
        self._tag = ""
        self._report = report
        self._known: set[str] = set()  # the runs that were there before this one
        self._run: str | None = None
        self._seen = 0  # frames of the variation being drawn
        self._variation = 1
        self._variations = 1
        self._listening = False
        self.names: list[str] = []  # the copies made, in the exchange folder; the job deletes them when it ends

    def start(self, tag: str) -> None:
        """Note the runs there are now, so the one this `canvas act` makes is the one that is not among them.

        `tag` names the job; the copies are called after it.
        """
        self._tag = tag
        with contextlib.suppress(FugueError):
            self._known = {str(row["id"]) for row in self._fugue.query(["runs", "list"]).get("runs", [])}
        self._listening = True

    def stop(self) -> None:
        self._listening = False

    def on_line(self, line: str) -> None:
        found = FRAME.match(line)
        if not (found and self._listening):
            return
        variation, variations = int(found.group(1) or 1), int(found.group(2) or 1)
        if variation != self._variation:  # the next variation's run: its frames are counted from 1 again
            self._variation, self._seen, self._run = variation, 0, None
        self._variations = variations
        self._seen += 1
        step, total, preview = self._seen, None, None
        with contextlib.suppress(FugueError, OSError, KeyError, ValueError, TypeError):
            total, preview = self._look(found.group(3), step)
        event: dict[str, Any] = {"event": "progress", "step": step, "of": total, "preview": preview}
        if variations > 1:
            event.update(variation=variation, variations=variations)
        self._report(event)

    def _look(self, node: str, step: int) -> tuple[int | None, str | None]:
        """The estimated number of frames and the copy of frame number `step`, or None for what Fugue did not say."""
        found: tuple[int | None, str | None] = (None, None)
        for pause in LOOKS:
            time.sleep(pause)
            events = self._events(node, step)
            if events is None:
                continue
            at, rest = events
            progress = next(
                (e["value"] for e in rest if e.get("event") == "node.progress" and e.get("node") == node), None
            )
            found = (self._frames_in_all(step, progress), self._copy(Path(at["image"]["path"]), step))
            if progress is not None:
                break
        return found

    @staticmethod
    def _frames_in_all(step: int, progress: object) -> int | None:
        """Frame `step` came when the sampler had done `progress` of its work: so about step / progress frames."""
        if isinstance(progress, int | float) and progress > 0 and math.isfinite(progress):
            return max(step, round(step / progress))
        return None

    def _events(self, node: str, step: int) -> tuple[dict[str, Any], list[dict[str, Any]]] | None:
        """The `step`th preview event of `node` in this run, and the events after it, once there."""
        run = self._run or self._find_run(node)
        if run is None:
            return None
        events = self._fugue.query(["runs", "events", run]).get("events", [])
        frames = [i for i, e in enumerate(events) if e.get("event") == "node.preview" and e.get("node") == node]
        if len(frames) < step:
            return None
        self._run = run
        return events[frames[step - 1]], events[frames[step - 1] + 1 :]

    def _find_run(self, node: str) -> str | None:
        """The new run that shows previews of `node`: the one this `canvas act` started, or with variations, the one
        of the variation being drawn."""
        if self._variations > 1:
            new = sorted(str(row["id"]) for row in self._fugue.query(["runs", "list"]).get("runs", []))
            new = [run for run in new if run not in self._known]
            if len(new) < self._variation:
                return None
            events = self._fugue.query(["runs", "events", new[self._variation - 1]]).get("events", [])
            shows = any(e.get("event") == "node.preview" and e.get("node") == node for e in events)
            return new[self._variation - 1] if shows else None
        for row in self._fugue.query(["runs", "list"]).get("runs", []):
            run = str(row["id"])
            if run in self._known:
                continue
            events = self._fugue.query(["runs", "events", run]).get("events", [])
            if any(e.get("event") == "node.preview" and e.get("node") == node for e in events):
                return run
        return None

    def _copy(self, source: Path, step: int) -> str | None:
        """The frame as it is now, in a file that will not change: written beside, then renamed into place."""
        which = f"{self._variation}-" if self._variations > 1 else ""
        target = self._folder / f"fp-{self._tag}-preview-{which}{step}.png"
        partial = target.with_name(target.name + ".part")
        try:
            shutil.copyfile(source, partial)
            os.replace(partial, target)
        except OSError:
            partial.unlink(missing_ok=True)
            return None
        if target.name not in self.names:
            self.names.append(target.name)
        return str(target)
