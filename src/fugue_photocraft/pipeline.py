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
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .actions import NONE, Action, Params
from .control import ControlError
from .crop import Box, padded_box
from .fugue import Cancelled, Fugue, FugueError
from .job import Event, Job, Refused, State
from .photocraft import DocState, DocumentMoved, PhotoCraft
from .previews import Previews
from .results import RESULTS, Back, Handed
from .variations import Record, Store

# The `failed` line's code when Fugue finished but the document could not take the result (closed, another picture
# active, or resized): a program tells "ready, not pasted" from "did not finish" by it, and offers `saved_to`.
NOT_PASTED = "not_pasted"
# The `failed` line's code when a door's run is refused because the person switched documents after the pick.
DOCUMENT_CHANGED = "document_changed"


@dataclass(frozen=True)
class Made:
    """What Fugue made besides the result: for variations, each one's seed and picture."""

    seeds: list[Any] = field(default_factory=list)
    previews: list[str | None] = field(default_factory=list)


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
    store: Store | None = None  # where a job with variations is kept for `pick`, `keep` and `discard`
    thumbnail: int = 320  # the width of the picture of each variation

    @property
    def result_dir(self) -> Path:
        return self.back or self.exchange


def run_job(action: Action, params: Params, setup: Setup) -> Job:
    """Run `action` on the active document. The returned job is Done, Failed or Cancelled."""
    job = Job(id=secrets.token_hex(3), action=action.name, on_state=setup.on_state)
    kind = RESULTS[action.result_for(params)]
    count = params.count
    grouped = count > 1 and not kind.one_each  # variations that land in one group of layers, to pick from
    tag = f"{action.name}-{job.id}"
    picture, result = f"fp-{tag}-picture.png", f"fp-{tag}-result.{kind.extension}"
    mask = f"fp-{tag}-mask.png"
    more = [f"fp-{tag}-result-{n}.{kind.extension}" for n in range(2, count + 1)] if kind.one_each else []
    start: DocState | None = None
    keep_active = guard_hit = False
    try:
        job.send(Event.START)
        start = setup.pc.active()
        if start is None:
            raise Refused("No document is open in PhotoCraft.")
        if params.document not in (None, start.key):
            picked = str(params.document).partition(":")[2]
            raise Refused(f"The active document is now {start.name}, not {picked}.", DOCUMENT_CHANGED)
        why = action.problems(params, start.selection is not None)
        if why:
            raise Refused(why)
        # The selection bounds the work only for an action that takes one; for the others it is left alone.
        selection = start.selection if action.selection_for(params) != NONE else None
        box = start.size
        if selection and not action.whole:
            box = padded_box(selection, action.margin, start.width, start.height)
        if grouped:
            if setup.store is None:
                raise Refused("Variations need a place to keep the job. This program did not give one.")
            setup.store.prune()
        setup.say(f"Handing {box.width}x{box.height} px of {start.name} to Fugue")

        setup.fugue.raise_if_cancelled()
        began = time.monotonic()
        # A picture made from words reads none of the document's pixels: only the selection's mask goes over, if any.
        sent = None if action.blank else picture
        setup.pc.hand_out(box, start.size, sent, mask if selection else None, tag)
        job.timed("out", began)
        job.send(Event.HANDED_OUT)

        began = time.monotonic()
        made = _generate(action, params, setup, job, tag, sent, box, mask if selection else None, result, more)
        job.timed("fugue", began)
        job.send(Event.GENERATED)

        setup.fugue.raise_if_cancelled()
        began = time.monotonic()
        try:
            if kind.edits_origin:  # before Fugue's result is opened, which makes it the active document
                setup.pc.check_unmoved(start, active=True)
            back = Back(
                pc=setup.pc,
                origin=start,
                result=result,
                offset=(box.x, box.y),
                base=action.base_name,
                hides_picture=action.hides_picture,
                values=action.values(params),
                key=f"fugue-photocraft-{tag}",
                title=action.title(start.name, params) if action.document_name else "",
                variations=count,
                group=action.group,
                more=tuple(more),
            )
            handed = kind.hand_back(back)
            job.layer, job.document, job.documents = handed.layer, handed.document, list(handed.documents)
            job.selected = handed.selected
            keep_active = kind.opens_document
            if grouped:
                _keep_variations(setup, job, action, start, back, handed, made, box)
        except DocumentMoved as moved:
            guard_hit = True
            kept = _keep(setup.result_dir / result, setup.results, f"{tag}.{kind.extension}")
            job.saved_to = str(kept)
            # The first sentence is the whole story (Fugue shows only it); a selection is loaded, not pasted.
            nothing = "your selection is as it was" if kind.selects else "it was not pasted"
            ready = f"Fugue's result is ready, but {moved}, so {nothing}."
            raise Refused(f"{ready} Fugue's result is kept in {kept}.", NOT_PASTED) from None
        job.timed("back", began)
        job.send(Event.HANDED_BACK)
    except Cancelled:
        job.send(Event.CANCEL, "Cancelled; the document is as it was.")
    except (Refused, ControlError, FugueError) as error:
        # A select job that Fugue could not finish (nothing matched) changed nothing: the selection is as it was.
        job.send(Event.FAIL, f"{error} {kind.unchanged}".strip() if isinstance(error, FugueError) else str(error))
        job.code = error.code if isinstance(error, (FugueError, Refused)) else None
    finally:
        _tidy(
            setup,
            None if guard_hit or keep_active else start,
            [picture, mask],
            [result, *more, *(setup.previews.names if setup.previews else [])],
        )
        if setup.store and grouped and not job.variations:  # nothing landed, or nothing could be kept
            setup.store.drop(job.id)
    return job


NO_SELECTION_OUT = "This Fugue cannot hand a selection back (`canvas act --selection-out` needs a newer one)."


def _generate(
    action: Action,
    params: Params,
    setup: Setup,
    job: Job,
    tag: str,
    picture: str | None,
    box: Box,
    mask: str | None,
    result: str,
    more: list[str],
) -> Made:
    fugue, root, back = setup.fugue, setup.exchange, setup.result_dir
    setup.say("Fugue is working")
    name = f"PhotoCraft {tag}"
    if picture is None:  # nothing of the picture is read: a blank canvas of the area the result is made for
        # A new document has no area; a layer's is the box, so Fugue has the shape (a whole picture, or the selection).
        size = f"{box.width}x{box.height}" if RESULTS[action.result_for(params)].edits_origin else "16x16"
        imported = fugue.run(["canvas", "new", "--size", size, "--name", name])
    else:
        imported = fugue.run(["canvas", "import", str(root / picture), "--name", name])
    canvas = imported["canvas"]
    made: list[str] = []
    seeds: list[Any] = []
    pictures: list[str | None] = []
    watch = setup.previews
    selects = RESULTS[action.result_for(params)].selects
    try:
        # Its one layer is the picture: named, so the result can be told from it whatever Fugue does to the canvas.
        # A selection is not read from the canvas, so it needs no name there: one Fugue start (about 0.4 s) fewer.
        if not selects:
            fugue.run(["canvas", "layer", "rename", canvas, "0", action.base_name])
        if watch:
            watch.start(tag)
        act = ["canvas", "act", canvas, action.action_for(params), *action.fugue_args(params)]
        if mask:
            act += ["--selection", str(root / mask)]
        if selects:  # a select action makes a selection, not a picture: Fugue writes it as a mask the picture's size
            act += ["--selection-out", str(back / result)]
        try:
            reply = fugue.run([*act, "--wait"], on_line=watch.on_line if watch else None)
        except FugueError as error:
            if selects and error.code == "usage" and "--selection-out" in str(error):  # a Fugue from before it
                raise FugueError(NO_SELECTION_OUT, error.code) from None
            raise
        made = [str(each) for each in reply.get("canvases") or []]  # an action that makes a canvas of its own
        if selects:
            if not (back / result).is_file():
                raise FugueError(NO_SELECTION_OUT)
        else:
            fugue.run(["canvas", "export", made[0] if made else canvas, str(back / result)])
        if more:  # variations of an action that makes a canvas apiece: a result file for each
            if len(made) != len(more) + 1:
                raise FugueError(f"Fugue made {len(made)} of the {len(more) + 1} variations.")
            for each, name_of in zip(made[1:], more, strict=True):
                fugue.run(["canvas", "export", each, str(back / name_of)])
        if params.count > 1 and not RESULTS[action.result_for(params)].one_each:
            seeds, pictures = _variation_pictures(setup, job, canvas, reply, params.count)
    finally:
        if watch:
            watch.stop()
        # The canvases were only the way to Fugue: no job leaves one in the person's list.
        for each in [canvas, *made]:
            fugue.remove_canvas(each)
    return Made(seeds, pictures)


def _variation_pictures(
    setup: Setup, job: Job, canvas: str, reply: dict[str, Any], count: int
) -> tuple[list[Any], list[str | None]]:
    """Each variation's seed (Fugue says) and a picture of it alone on the picture, for the person to choose by."""
    assert setup.store is not None
    names = [str(layer.get("name", "")) for layer in reply.get("layers") or []]
    if len(names) != count:
        raise FugueError(f"Fugue made {len(names)} of the {count} variations.")
    seeds = [run.get("seed") for run in reply.get("runs") or []]
    folder = setup.store.folder(job.id)
    paths = [folder / f"preview-{index}.png" for index in range(1, count + 1)]
    return seeds, setup.fugue.pictures_of(canvas, names, paths, setup.thumbnail)


def _keep_variations(
    setup: Setup, job: Job, action: Action, start: DocState, back: Back, handed: Handed, made: Made, box: Box
) -> None:
    """Keep what `pick`, `keep` and `discard` need, and put the variations in the job."""
    assert setup.store is not None
    kept = setup.store.folder(job.id) / "result.psd"
    try:
        shutil.copyfile(setup.result_dir / back.result, kept)
    except (
        OSError
    ) as error:  # the variations are in the document and one undo takes them out; only the commands are lost
        setup.say(f"The variations could not be kept for pick, keep and discard ({error.strerror or error}).")
        return
    layers = [
        {
            "index": member.index,
            "id": member.id,
            "name": member.name,
            "preview": made.previews[member.index - 1] if member.index <= len(made.previews) else None,
            "seed": made.seeds[member.index - 1] if member.index <= len(made.seeds) else None,
        }
        for member in handed.members
    ]
    setup.store.save(
        Record(
            job=job.id,
            action=action.name,
            group_name=action.group,
            document={"index": start.index, "name": start.name, "path": start.path},
            before=list(handed.before),
            history=list(handed.history),
            group=handed.group or 0,
            layers=layers,
            visible=1,
            key=back.key,
            base=action.base_name,
            offset=[box.x, box.y],
            result=str(kept),
        )
    )
    job.variations = [
        {"index": each["index"], "layer": each["name"], "preview": each["preview"], "seed": each["seed"]}
        for each in layers
    ]
    job.visible = 1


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
