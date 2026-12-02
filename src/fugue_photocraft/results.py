"""What Fugue's result becomes in PhotoCraft: one handler per kind of result, chosen by an action's `result`.

- `layer`: one new masked layer where the work was (a fill, a removal, a cutout). One history step.
- `grow`: the document grows on one side and the new area, seam included, comes back as a layer. One history step:
  the resize and the paste share a `coalesce` key, which PhotoCraft joins into one step, so one undo restores
  the size and the layers. A result that came out as two steps is undone and refused, never shipped.
- `document`: the result opens as a new unsaved document; the original is not touched.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass

from .control import ControlError
from .job import Refused
from .photocraft import DocState, PhotoCraft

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


@dataclass(frozen=True)
class Handed:
    layer: str | None = None  # the layer(s) pasted, top first
    document: str | None = None  # the document made


def hand_back_layer(back: Back) -> Handed:
    pc = back.pc
    source = pc.open_result(back.result)
    rows = pc.result_layers(source, back.base)
    pc.check_unmoved(back.origin)
    names = pc.paste(back.origin, source, rows, back.offset)
    pc.finish_paste(back.origin)
    return Handed(layer=", ".join(names))


def hand_back_grow(back: Back) -> Handed:
    pc, origin = back.pc, back.origin
    source = pc.open_result(back.result)
    size = pc.size_of(source)
    if size[0] < origin.width or size[1] < origin.height or size == (origin.width, origin.height):
        raise ControlError("Fugue's result is not bigger than the picture, so there is nothing to grow into.")
    rows = pc.result_layers(source, back.base)
    pc.check_unmoved(origin)
    pc.grow(origin, size, ANCHOR[back.values["side"]], back.key)
    try:
        names = pc.paste(origin, source, rows, (0, 0), back.key)
    except ControlError:
        pc.undo(1)
        raise
    if not pc.inspect(origin.index).one_step_after(origin):
        pc.undo(2)
        raise Refused("PhotoCraft kept the resize and the new layer as two history steps, so nothing was changed.")
    pc.finish_paste(origin)
    return Handed(layer=", ".join(names))


def hand_back_document(back: Back) -> Handed:
    pc = back.pc
    source = pc.open_result(back.result)
    pc.open_as_new_document(source, back.title)
    return Handed(document=back.title)


@dataclass(frozen=True)
class ResultKind:
    extension: str  # the file Fugue's result is exported as
    edits_origin: bool  # whether the person's document is changed, so it must still be as the job found it
    opens_document: bool  # whether a document is left open and active for the person
    hand_back: Callable[[Back], Handed]
    done: Callable[[Handed], str]  # what to say, in words


RESULTS: dict[str, ResultKind] = {
    "layer": ResultKind(
        "psd",
        True,
        False,
        hand_back_layer,
        lambda _: "Done: one new layer with a mask. Undo once to remove it.",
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
        lambda handed: f'Done: "{handed.document}" is open as a new document. The original is as it was.',
    ),
}
