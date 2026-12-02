"""One job from the person's selection to one new masked layer.

PhotoCraft -> files -> `fugue canvas act` -> a PSD -> PhotoCraft. Every step moves the job's state; every way
out leaves PhotoCraft as it was found and the exchange folder empty of this job's files.
"""

from __future__ import annotations

import secrets
import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .actions import Action, Params
from .control import ControlError
from .crop import padded_box
from .fugue import Cancelled, Fugue, FugueError
from .job import Event, Job, Refused, State
from .photocraft import DocState, DocumentMoved, PhotoCraft
from .previews import Previews


@dataclass
class Setup:
    pc: PhotoCraft
    fugue: Fugue
    exchange: Path  # PhotoCraft's automation root; Fugue is given absolute paths into it
    results: Path  # where a result is kept when it cannot be pasted
    say: Callable[[str], None] = lambda text: None
    on_state: Callable[[State], None] | None = None  # told of each state the job enters
    previews: Previews | None = None  # turns Fugue's preview frames into files and progress, when someone reads them


def run_job(action: Action, params: Params, setup: Setup) -> Job:
    """Run `action` on the active document's selection. The returned job is Done, Failed or Cancelled."""
    job = Job(id=secrets.token_hex(3), action=action.name, on_state=setup.on_state)
    tag = f"{action.name}-{job.id}"
    picture, mask, result = f"fp-{tag}-picture.png", f"fp-{tag}-mask.png", f"fp-{tag}-result.psd"
    start: DocState | None = None
    guard_hit = False
    try:
        job.send(Event.START)
        start = setup.pc.active()
        if start is None:
            raise Refused("No document is open in PhotoCraft.")
        why = action.problems(params, start.selection is not None)
        if why:
            raise Refused(why)
        box = padded_box(start.selection, action.margin, start.width, start.height) if start.selection else start.size
        setup.say(f"Handing {box.width}x{box.height} px of {start.name} to Fugue")

        setup.fugue.raise_if_cancelled()
        began = time.monotonic()
        setup.pc.hand_out(box, start.size, picture, mask, tag)
        job.timed("out", began)
        job.send(Event.HANDED_OUT)

        began = time.monotonic()
        _generate(action, params, setup, job, tag, picture, mask, result)
        job.timed("fugue", began)
        job.send(Event.GENERATED)

        setup.fugue.raise_if_cancelled()
        began = time.monotonic()
        try:
            _check_untouched(setup.pc, start)
            job.layer = ", ".join(setup.pc.hand_back(result, start, (box.x, box.y)))
        except DocumentMoved as moved:
            guard_hit = True
            kept = _keep(setup.exchange / result, setup.results, f"{tag}.psd")
            job.saved_to = str(kept)
            raise Refused(f"{moved} Nothing was pasted. Fugue's result is kept in {kept}.") from None
        job.timed("back", began)
        job.send(Event.HANDED_BACK)
    except Cancelled:
        job.send(Event.CANCEL, "Cancelled; the document is as it was.")
    except (Refused, ControlError, FugueError) as error:
        job.send(Event.FAIL, str(error))
    finally:
        _tidy(
            setup,
            start if not guard_hit else None,
            [picture, mask, result, *(setup.previews.names if setup.previews else [])],
        )
    return job


def _generate(
    action: Action, params: Params, setup: Setup, job: Job, tag: str, picture: str, mask: str, result: str
) -> None:
    fugue, root = setup.fugue, setup.exchange
    setup.say("Fugue is working")
    imported = fugue.run(["canvas", "import", str(root / picture), "--name", f"PhotoCraft {tag}"])
    canvas = imported["canvas"]
    watch = setup.previews
    if watch:
        watch.start(tag)
    try:
        act = ["canvas", "act", canvas, action.fugue_action, *action.fugue_args(params)]
        if action.needs_selection:
            act += ["--selection", str(root / mask)]
        fugue.run([*act, "--wait"], on_line=watch.on_line if watch else None)
        fugue.run(["canvas", "export", canvas, str(root / result)])
    finally:
        if watch:
            watch.stop()
        # The canvas was only the way to Fugue: no fill leaves one in the person's list.
        fugue.remove_canvas(canvas)


def _check_untouched(pc: PhotoCraft, start: DocState) -> None:
    """The guard: paste only where the job started, and only if nothing was done there meanwhile."""
    now = pc.active()
    if now is None:
        raise DocumentMoved("No document is open in PhotoCraft any more.")
    moved = now.moved_from(start)
    if moved:
        raise DocumentMoved(moved)


def _keep(source: Path, folder: Path, name: str) -> Path:
    target = folder / name
    shutil.copy2(source, target)
    return target


def _tidy(setup: Setup, start: DocState | None, files: list[str]) -> None:
    """Close what the job opened in PhotoCraft and delete what it wrote to the exchange folder."""
    try:
        setup.pc.restore(start)
    except ControlError as error:
        setup.say(f"Could not tidy PhotoCraft: {error}")
    for name in files:
        (setup.exchange / name).unlink(missing_ok=True)
