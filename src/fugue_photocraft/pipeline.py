"""One job from the person's picture (and selection) to what the action makes: a masked layer, a grown picture
with a layer, or a new document.

PhotoCraft -> files -> `fugue canvas act` -> a PSD or PNG -> PhotoCraft. Every step moves the job's state; every
way out leaves PhotoCraft as it was found and the exchange folder empty of this job's files.
"""

from __future__ import annotations

import secrets
import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .actions import NONE, Action, Params
from .control import ControlError
from .crop import padded_box
from .fugue import Cancelled, Fugue, FugueError
from .job import Event, Job, Refused, State
from .photocraft import DocState, DocumentMoved, PhotoCraft
from .previews import Previews
from .results import RESULTS, Back


@dataclass
class Setup:
    pc: PhotoCraft
    fugue: Fugue
    exchange: Path  # where PhotoCraft saves (its write root); Fugue is given absolute paths into it
    results: Path  # where a result is kept when it cannot be pasted
    say: Callable[[str], None] = lambda text: None
    on_state: Callable[[State], None] | None = None  # told of each state the job enters
    previews: Previews | None = None  # turns Fugue's preview frames into files and progress, when someone reads them
    back: Path | None = None  # where Fugue's result goes and PhotoCraft opens it (its read root); default: exchange

    @property
    def result_dir(self) -> Path:
        return self.back or self.exchange


def run_job(action: Action, params: Params, setup: Setup) -> Job:
    """Run `action` on the active document. The returned job is Done, Failed or Cancelled."""
    job = Job(id=secrets.token_hex(3), action=action.name, on_state=setup.on_state)
    kind = RESULTS[action.result]
    tag = f"{action.name}-{job.id}"
    picture, result = f"fp-{tag}-picture.png", f"fp-{tag}-result.{kind.extension}"
    mask = f"fp-{tag}-mask.png"
    start: DocState | None = None
    keep_active = guard_hit = False
    try:
        job.send(Event.START)
        start = setup.pc.active()
        if start is None:
            raise Refused("No document is open in PhotoCraft.")
        why = action.problems(params, start.selection is not None)
        if why:
            raise Refused(why)
        # The selection bounds the work only for an action that takes one; for the others it is left alone.
        selection = start.selection if action.selection != NONE else None
        box = padded_box(selection, action.margin, start.width, start.height) if selection else start.size
        setup.say(f"Handing {box.width}x{box.height} px of {start.name} to Fugue")

        setup.fugue.raise_if_cancelled()
        began = time.monotonic()
        setup.pc.hand_out(box, start.size, picture, mask if selection else None, tag)
        job.timed("out", began)
        job.send(Event.HANDED_OUT)

        began = time.monotonic()
        _generate(action, params, setup, job, tag, picture, mask if selection else None, result)
        job.timed("fugue", began)
        job.send(Event.GENERATED)

        setup.fugue.raise_if_cancelled()
        began = time.monotonic()
        try:
            if kind.edits_origin:
                _check_untouched(setup.pc, start)
            back = Back(
                pc=setup.pc,
                origin=start,
                result=result,
                offset=(box.x, box.y),
                base=action.base_name,
                values=action.values(params),
                key=f"fugue-photocraft-{tag}",
                title=action.title(start.name, params) if action.document_name else "",
            )
            handed = kind.hand_back(back)
            job.layer, job.document = handed.layer, handed.document
            keep_active = kind.opens_document
        except DocumentMoved as moved:
            guard_hit = True
            kept = _keep(setup.result_dir / result, setup.results, f"{tag}.{kind.extension}")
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
            None if guard_hit or keep_active else start,
            [picture, mask],
            [result, *(setup.previews.names if setup.previews else [])],
        )
    return job


def _generate(
    action: Action, params: Params, setup: Setup, job: Job, tag: str, picture: str, mask: str | None, result: str
) -> None:
    fugue, root, back = setup.fugue, setup.exchange, setup.result_dir
    setup.say("Fugue is working")
    imported = fugue.run(["canvas", "import", str(root / picture), "--name", f"PhotoCraft {tag}"])
    canvas = imported["canvas"]
    made: list[str] = []
    watch = setup.previews
    try:
        # Its one layer is the picture: named, so the result can be told from it whatever Fugue does to the canvas.
        fugue.run(["canvas", "layer", "rename", canvas, "0", action.base_name])
        if watch:
            watch.start(tag)
        act = ["canvas", "act", canvas, action.action_for(params), *action.fugue_args(params)]
        if mask:
            act += ["--selection", str(root / mask)]
        reply = fugue.run([*act, "--wait"], on_line=watch.on_line if watch else None)
        made = [str(each) for each in reply.get("canvases") or []]  # an action that makes a canvas of its own
        fugue.run(["canvas", "export", made[0] if made else canvas, str(back / result)])
    finally:
        if watch:
            watch.stop()
        # The canvases were only the way to Fugue: no job leaves one in the person's list.
        for each in [canvas, *made]:
            fugue.remove_canvas(each)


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


def _tidy(setup: Setup, start: DocState | None, sent: list[str], received: list[str]) -> None:
    """Close what the job opened in PhotoCraft and delete what it wrote to the exchange folder."""
    try:
        setup.pc.restore(start)
    except ControlError as error:
        setup.say(f"Could not tidy PhotoCraft: {error}")
    for folder, names in ((setup.exchange, sent), (setup.result_dir, received)):
        for name in names:
            if name:
                (folder / name).unlink(missing_ok=True)
