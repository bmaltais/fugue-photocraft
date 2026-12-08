"""What Fugue's result becomes in PhotoCraft: one handler per kind of result, chosen by an action's `result`.

- `layer`: one new masked layer where the work was (a fill, a removal, a cutout). One history step. Several variations
  (Fugue's Count N) come as one group of masked layers, the first shown: still one `layer.copyToDocument`, one step.
  A result that replaces the picture (a cutout) also hides the layers the picture was made from, in the same step
  (a shared `coalesce` key), so the background is gone at once; two steps are undone and refused, as for `grow`.
- `grow`: the document grows on one side, or to a shape on both (the picture held in the middle), and the new area,
  seam included, comes back as a layer (a growth in rounds, a big jump, comes as one pair of layers for each round).
  One history step: the resize and the paste share a `coalesce` key, which PhotoCraft joins into one step, so one
  undo restores the size and the layers. A result that came out as two steps is undone and refused, never shipped.
- `document`: the result opens as a new unsaved document; the original is not touched.
- `selection`: the result is a mask the picture's size and becomes the document's selection, replacing the one there.
  One history step; no layer and no pixel changes.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from .control import ControlError
from .job import Refused
from .photocraft import DocState, PhotoCraft, in_variation_order

# Where the picture is held when the document grows on `side`: the other edge.
ANCHOR = {"left": "right", "right": "left", "top": "bottom", "bottom": "top"}


@dataclass(frozen=True)
class Back:
    """What a handler is given."""

    pc: PhotoCraft
    origin: DocState  # the person's document as the job found it
    result: str  # Fugue's result, a file under the exchange folder
    offset: tuple[int, int]  # where the handed-over picture sat in the document
    base: str  # the name of the layer that was the handed-over picture
    values: Mapping[str, str]  # the action's inputs
    key: str  # a name for this job's history step
    title: str  # the name for a new document
    hides_picture: bool = False  # the layers shown when the picture was handed over are hidden in the paste's step
    variations: int = 1  # how many variations Fugue made; more than 1 lands them in a group
    group: str = ""  # the group's name
    more: tuple[str, ...] = ()  # the results of variations 2 to N, for a kind that makes a document for each


@dataclass(frozen=True)
class Member:
    """One variation, as it sits in the person's document."""

    index: int  # 1 to N
    id: int  # its layer id in the document
    name: str


@dataclass(frozen=True)
class Handed:
    layer: str | None = None  # the layer(s) pasted, top first; for variations, the group
    document: str | None = None  # the document made (the first, for variations)
    documents: tuple[str, ...] = ()  # every document made, when there are variations
    group: int | None = None  # the group's layer id, for variations
    members: tuple[Member, ...] = ()  # the variations, 1 first
    before: tuple[str, ...] = ()  # the document's history right before the paste (the person may have edited it)
    history: tuple[str, ...] = ()  # the document's history right after the paste
    selected: bool = False  # the result is the document's selection now
    hid_picture: bool = False  # the layers the picture was made from are hidden: only the result shows


def hand_back_layer(back: Back) -> Handed:
    pc = back.pc
    source = pc.open_result(back.result)
    rows = pc.result_layers(source, back.base)
    if back.variations == 1:
        now = pc.check_unmoved(back.origin)
        if back.hides_picture:
            return _replace_picture(back, source, rows, now)
        pasted = pc.paste(back.origin, source, rows, back.offset)
        pc.finish_paste(back.origin)
        return Handed(layer=", ".join(pasted.names))
    if len(rows) != back.variations:
        raise ControlError(
            f"Fugue's result has {len(rows)} new layers, not the {back.variations} variations asked for."
        )
    ordered = in_variation_order(rows)
    group = pc.group_variations(source, ordered, back.group)
    before = pc.check_unmoved(back.origin).history
    # The key is the job's: a later pick joins this step instead of adding one.
    pasted = pc.paste(back.origin, source, [group], back.offset, back.key)
    pc.finish_paste(back.origin)
    try:
        if len(pasted.ids) != 1:
            raise ControlError("PhotoCraft did not report the copied group.")
        inside = pc.members(back.origin.index, pasted.ids[0])
        if len(inside) != back.variations:
            raise ControlError("The copied group does not hold the variations.")
        history = pc.inspect(back.origin.index).history
    except ControlError:
        pc.undo(1)  # the group is in but cannot be told apart: not left behind
        raise
    members = tuple(
        Member(index, int(row["id"]), str(row.get("name", "")))
        for index, row in enumerate(in_variation_order(inside), start=1)
    )
    return Handed(layer=back.group, group=pasted.ids[0], members=members, before=before, history=history)


def _replace_picture(back: Back, source: int, rows: list[dict[str, Any]], now: DocState) -> Handed:
    """Paste the result and hide every layer that was shown, as one history step: the picture the result was made from
    is all of them merged, so the result alone is what the person sees. Nothing is deleted or rewritten."""
    pc, origin = back.pc, back.origin
    shown = [int(row["id"]) for row in pc.layers(origin.index) if not row.get("depth") and row.get("visible", True)]
    pc.activate(origin.index)
    names = pc.paste(origin, source, rows, back.offset, back.key).names
    try:
        pc.set_visible(shown, False, back.key)
    except ControlError:
        pc.undo(1)
        raise
    if not pc.inspect(origin.index).one_step_after(now):
        pc.undo(2)
        raise Refused(
            "PhotoCraft kept the new layer and the hidden picture as two history steps, so nothing was changed."
        )
    pc.finish_paste(origin)
    return Handed(layer=", ".join(names))


def hand_back_grow(back: Back) -> Handed:
    pc, origin = back.pc, back.origin
    source = pc.open_result(back.result)
    size = pc.size_of(source)
    if size[0] < origin.width or size[1] < origin.height or size == (origin.width, origin.height):
        raise ControlError("Fugue's result is not bigger than the picture, so there is nothing to grow into.")
    rows = pc.result_layers(source, back.base)
    now = pc.check_unmoved(origin)  # one step after this, not after the job's start: the person may have edited
    # A shape grows the same on both sides (Fugue's `--ratio`): the picture is held in the middle. One side holds it
    # at the edge opposite.
    anchor = "center" if back.values.get("ratio", "none") != "none" else ANCHOR[back.values["side"]]
    pc.grow(origin, size, anchor, back.key)
    try:
        names = pc.paste(origin, source, rows, (0, 0), back.key).names
    except ControlError:
        pc.undo(1)
        raise
    if not pc.inspect(origin.index).one_step_after(now):
        pc.undo(2)
        raise Refused("PhotoCraft kept the resize and the new layer as two history steps, so nothing was changed.")
    pc.finish_paste(origin)
    return Handed(layer=", ".join(names))


def hand_back_selection(back: Back) -> Handed:
    """Fugue's mask becomes PhotoCraft's selection, as one history step. Nothing else in the document changes."""
    pc, origin = back.pc, back.origin
    source = pc.open_result(back.result)
    if pc.size_of(source) != (origin.width, origin.height):
        width, height = pc.size_of(source)
        raise ControlError(
            f"Fugue's selection is {width} x {height} px but the picture is {origin.width} x {origin.height} px."
        )
    pc.check_unmoved(origin)
    pc.load_selection(origin, source)
    pc.finish_paste(origin)
    return Handed(selected=True)


def hand_back_document(back: Back) -> Handed:
    """The result opens as a new document. Variations open one each, "title (n of N)", the first in front."""
    pc = back.pc
    files = (back.result, *back.more)
    titles = (
        [back.title] if len(files) == 1 else [f"{back.title} ({n} of {len(files)})" for n in range(1, len(files) + 1)]
    )
    for file, title in zip(files, titles, strict=True):
        pc.open_as_new_document(pc.open_result(file), title)
    pc.show(titles[0])
    return Handed(document=titles[0], documents=tuple(titles) if len(titles) > 1 else ())


@dataclass(frozen=True)
class ResultKind:
    extension: str  # the file Fugue's result is exported as
    edits_origin: bool  # whether the person's document is changed, so it must still be as the job found it
    opens_document: bool  # whether a document is left open and active for the person
    hand_back: Callable[[Back], Handed]
    done: Callable[[Handed], str]  # what to say, in words
    one_each: bool = False  # variations are a document each, not a group of layers to pick from
    selects: bool = False  # Fugue's result is a selection, written as a mask file, not a picture exported from a canvas
    unchanged: str = ""  # what to add to Fugue's reason when it failed: what the person can rely on


RESULTS: dict[str, ResultKind] = {
    "layer": ResultKind(
        "psd",
        True,
        False,
        hand_back_layer,
        lambda handed: (
            "Done: the subject is on a new layer and the picture under it is hidden. Undo once to bring it back."
            if handed.hid_picture
            else "Done: one new layer with a mask. Undo once to remove it."
        ),
    ),
    "grow": ResultKind(
        "psd",
        True,
        False,
        hand_back_grow,
        lambda _: "Done: the picture grew and one new layer holds the new area. Undo once to take both back.",
    ),
    "document": ResultKind(
        "png",
        False,
        True,
        hand_back_document,
        lambda handed: (
            f"Done: {len(handed.documents)} new documents are open, "
            f'"{handed.document}" in front. The original is as it was.'
            if handed.documents
            else f'Done: "{handed.document}" is open as a new document. The original is as it was.'
        ),
        one_each=True,
    ),
    "selection": ResultKind(
        "png",
        True,
        False,
        hand_back_selection,
        lambda _: "Done: the selection is now what Fugue found. Undo once to bring back the one before.",
        selects=True,
        unchanged="Your selection is as it was.",
    ),
}
