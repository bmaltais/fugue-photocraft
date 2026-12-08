"""The document side: what the companion asks PhotoCraft to do, in terms of documents rather than calls."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from .control import ControlClient, ControlError
from .crop import Box

SELECTION_CHANNEL = "fugue selection"


# Fugue names variation n of N "<layer> (n of N)".
VARIATION_SUFFIX = re.compile(r"\s*\((\d+) of (\d+)\)$")


def in_variation_order(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`rows` (top first, as `result_layers` gives them) as variation 1, 2, ... By the "(n of N)" each name ends with;
    when the names do not say, by position: Fugue stacks each variation above the one before."""
    found = [VARIATION_SUFFIX.search(str(row.get("name", ""))) for row in rows]
    if all(found) and sorted(int(m.group(1)) for m in found if m) == list(range(1, len(rows) + 1)):
        return [
            row for _, row in sorted(zip((int(m.group(1)) for m in found if m), rows, strict=True), key=lambda p: p[0])
        ]
    return list(reversed(rows))


def without_variation_suffix(name: str) -> str:
    return VARIATION_SUFFIX.sub("", name)


DocumentId = tuple[int, str, str | None]


def document_id(entry: dict[str, Any]) -> DocumentId:
    """Which document an entry of `session.inspect` (or a job's record of one) is: its tab's place, its name and its
    file (None until saved). Every "is it still the same document" check compares these: a door's pick, the paste
    guard and the variations' guard."""
    return int(entry["index"]), str(entry["name"]), entry.get("path")


def document_key(index: int, name: str) -> str:
    """A document as a door event names it and `run --document` takes it back: its tab's place and its name."""
    return f"{index}:{name}"


# Why a finished result could not go back, as the end of "Fugue's result is ready, but ...".
CLOSED = "the picture was closed"
SWAPPED = "another picture is open in PhotoCraft"
RESIZED = "the picture changed size"


class DocumentMoved(Exception):
    """The job's document cannot take its result: it was closed, another is active, or it changed size. Its one
    argument is CLOSED, SWAPPED or RESIZED. Other edits do not count: the result is a new layer placed by offset."""


@dataclass(frozen=True)
class DocState:
    index: int
    name: str
    path: str | None
    history: tuple[str, ...]
    width: int
    height: int
    selection: Box | None

    @property
    def size(self) -> Box:
        return Box(0, 0, self.width, self.height)

    @property
    def id(self) -> DocumentId:
        return self.index, self.name, self.path

    @property
    def key(self) -> str:
        return document_key(self.index, self.name)

    def one_step_after(self, start: DocState) -> bool:
        """Whether this is `start` plus exactly one new history step. A full history drops its oldest as it grows."""
        return bool(self.history) and self.history == (start.history + self.history[-1:])[-len(self.history) :]


@dataclass(frozen=True)
class Pasted:
    names: list[str]
    ids: list[int]  # the ids the copies have in the document, top first


class PhotoCraft:
    def __init__(self, client: ControlClient, subdir: str = "") -> None:
        self.client = client
        self.subdir = subdir  # a folder under PhotoCraft's roots that the hand-over files are in, with its slash
        self._scratch: list[str] = []

    # --- reading

    def documents(self) -> tuple[int | None, list[dict[str, Any]]]:
        """The active document's index (None when nothing is open) and every open document."""
        session = self.client.call("ui.inspect")["session"]
        active = session["active"]
        return (None if active is None else int(active)), list(session["documents"])

    def inspect(self, index: int) -> DocState:
        info = self.client.execute("document.inspect", {"document": index})
        _, documents = self.documents()
        path = next((d.get("path") for d in documents if d["index"] == index), None)
        bounds = info.get("selectionBounds") if info.get("hasSelection") else None
        return DocState(
            index=index,
            name=str(info["name"]),
            path=path,
            history=tuple(str(step) for step in info["history"]),
            width=int(info["width"]),
            height=int(info["height"]),
            selection=Box.from_bounds(bounds) if bounds else None,
        )

    def active(self) -> DocState | None:
        index, documents = self.documents()
        return self.inspect(index) if index is not None and documents else None

    def _index_of(self, name: str) -> int | None:
        _, documents = self.documents()
        found = [d["index"] for d in documents if d["name"] == name]
        return int(found[-1]) if found else None

    def activate(self, index: int) -> None:
        self.client.execute("document.activate", {"document": index})

    # --- the hand-over out

    def hand_out(self, box: Box, whole: Box, picture: str | None, mask: str | None, tag: str) -> None:
        """Save the picture and, when the selection bounds the work, its mask, both cut to `box`, under the write root.

        The picture is a merged copy, so the person's layers are never touched. The selection is saved
        into the copy as a channel, the copy is cropped (a crop drops a plain selection but keeps
        channels), and the channel becomes a picture of its own. The active document is the person's again after.
        With no `picture` (Fugue reads none of it) only the mask is saved, and with no mask either nothing is.
        """
        if picture is None and mask is None:
            return
        origin = self.active()
        assert origin is not None
        copy = f"fugue-photocraft {tag} picture"
        mask_doc = f"fugue-photocraft {tag} mask"
        self._scratch += [copy, mask_doc]
        made = self.client.execute("image.duplicate", {"name": copy, "mergedOnly": True})  # the copy is now active
        if mask:
            # PhotoCraft 0.24's copy starts without the selection, so the person's document saves it into the copy
            # (as a channel, which a copy keeps), and only then is the copy the one worked on. 0.23 does the same.
            self.activate(origin.index)
            self.client.execute("select.saveSelection", {"name": SELECTION_CHANNEL, "document": int(made["document"])})
            self.activate(int(made["document"]))
        if box != whole:
            self.client.execute("image.crop", {"x": box.x, "y": box.y, "width": box.width, "height": box.height})
        if picture is not None:
            self.client.call("app.save", {"path": self.subdir + picture})
        if mask:
            self.client.execute(
                "channel.duplicate", {"channel": SELECTION_CHANNEL, "document": "new", "name": mask_doc}
            )
            self.client.call("app.save", {"path": self.subdir + mask})
        self.close_scratch()
        self.activate(origin.index)

    # --- the hand-over back

    def open_result(self, result: str) -> int:
        """Open Fugue's result as a document of its own (closed again by `close_scratch`) and return its index."""
        opened = self.client.call("app.open", {"path": self.subdir + result})
        name = str(opened["name"])
        self._scratch.append(name)
        index = self._index_of(name)
        if index is None:
            raise ControlError(f"PhotoCraft did not keep {name} open.")
        return index

    def size_of(self, index: int) -> tuple[int, int]:
        info = self.client.execute("document.inspect", {"document": index})
        return int(info["width"]), int(info["height"])

    def result_layers(self, source: int, base: str) -> list[dict[str, Any]]:
        """The layers Fugue's action made, top first: those above the layer that was the handed-over picture.

        An action that changes the picture's own layer (a cutout puts a mask on it) made none above it: then that
        layer is the result.
        """
        rows = self.client.execute("layer.list", {"document": source, "flat": True})["layers"]
        top = [row for row in rows if not row.get("depth")]
        named = [at for at, row in enumerate(top) if row.get("name") == base]
        if not named:
            raise ControlError(f"Fugue's result has no layer named {base}.")
        at = named[-1]
        return top[:at] or [top[at]]

    def check_unmoved(self, origin: DocState, active: bool = False) -> DocState:
        """`origin` as it is now. Raises DocumentMoved unless it is still open where it was, at the same size, and
        (with `active`) the active document. Edits in it are fine: they cannot misplace a layer pasted by offset."""
        index, documents = self.documents()
        ids = [document_id(d) for d in documents]
        if origin.id not in ids:
            elsewhere = any(id_[1:] == origin.id[1:] for id_ in ids)  # its file, in another tab
            raise DocumentMoved(SWAPPED if elsewhere else CLOSED)
        if active and index != origin.index:
            raise DocumentMoved(SWAPPED)
        now = self.inspect(origin.index)
        if (now.width, now.height) != (origin.width, origin.height):
            raise DocumentMoved(RESIZED)
        return now

    def paste(
        self,
        origin: DocState,
        source: int,
        rows: list[dict[str, Any]],
        offset: tuple[int, int],
        key: str | None = None,
        name: str | None = None,
    ) -> Pasted:
        """Copy `rows` of the open result into the person's document. One `layer.copyToDocument` is one history step,
        mask included, so one undo takes it back; a `key` joins it to the step before that has the same key."""
        params: dict[str, Any] = {
            "document": origin.index,
            "source": source,
            "layers": [row["id"] for row in rows],
            "offset": list(offset),
        }
        if key:
            params["coalesce"] = key
        if name:
            params["name"] = name
        copied = self.client.execute("layer.copyToDocument", params)
        ids = [int(each) for each in (copied or {}).get("layers") or []]
        return Pasted([name or str(row.get("name", "")) for row in rows], ids)

    # --- variations: layers in a group, one of them shown

    def group_variations(self, source: int, rows: list[dict[str, Any]], name: str) -> dict[str, Any]:
        """In the open result (a scratch document, so none of this is the person's history): the first of `rows`
        shown, the others hidden, all in one group called `name`. Returns the group's row."""
        self.activate(source)
        self.show_only(rows[0]["id"], [row["id"] for row in rows[1:]])
        self.client.execute("layer.select", {"layers": [row["id"] for row in rows]})
        made = self.client.execute("layer.groupLayers", {"name": name})
        group = int((made or {}).get("layer", -1))
        found = next((row for row in self.layers(source) if row.get("id") == group), None)
        if found is None:
            raise ControlError("PhotoCraft did not make the group for the variations.")
        return found

    def layers(self, document: int) -> list[dict[str, Any]]:
        """Every layer of `document`, flat, groups before their members, top first."""
        return list(self.client.execute("layer.list", {"document": document, "flat": True})["layers"])

    def members(self, document: int, group: int) -> list[dict[str, Any]]:
        """The layers directly inside the group `group` of `document`, top first."""
        return [row for row in self.layers(document) if row.get("parent") == group]

    def show_only(self, shown: int, hidden: list[int], key: str | None = None) -> None:
        """Show layer `shown` and hide `hidden`, in the active document. With the `key` of a history step, the
        visibility changes join that step instead of becoming steps of their own."""
        self.set_visible([shown], True, key)
        self.set_visible(hidden, False, key)

    def set_visible(self, layers: list[int], visible: bool, key: str | None = None) -> None:
        """Show or hide `layers` of the active document; with a `key`, as part of that history step."""
        if layers:
            params: dict[str, Any] = {"layers": layers, "visible": visible}
            if key:
                params["coalesce"] = key
            self.client.execute("layer.setProps", params)

    def select_layer(self, layer: int) -> None:
        self.client.execute("layer.select", {"layers": [layer]})  # not a history step

    def grow(self, origin: DocState, size: tuple[int, int], anchor: str, key: str) -> None:
        """Make the person's document `size` big, its picture held at `anchor`; the new area is transparent."""
        self.activate(origin.index)
        params = {
            "width": size[0],
            "height": size[1],
            "anchor": anchor,
            "extensionColor": "transparent",
            "coalesce": key,
        }
        self.client.execute("image.canvasSize", params)

    def load_selection(self, origin: DocState, source: int) -> None:
        """Make the picture open as document `source` (white is selected, gray partly) the selection of the person's
        document, replacing the one there. One history step ("Load Selection"); the document's pixels are not touched.

        Fugue writes a grayscale mask, which PhotoCraft opens as a gray document: its composite loads value for value,
        soft edges included. The mask is the picture's size: PhotoCraft refuses any other.
        """
        self.activate(origin.index)
        loaded = self.client.execute("select.loadSelection", {"document": source, "channel": "composite"})
        if not (loaded or {}).get("selected"):
            raise ControlError("PhotoCraft kept nothing of the selection Fugue made.")

    def undo(self, steps: int = 1) -> None:
        for _ in range(steps):
            self.client.execute("edit.undo", {})

    def redo(self, steps: int = 1) -> None:
        for _ in range(steps):
            self.client.execute("edit.redo", {})

    def open_as_new_document(self, source: int, name: str) -> None:
        """Make an unsaved document `name` of the open result, leave it active and close the result."""
        self.activate(source)
        self.client.execute("image.duplicate", {"name": name, "mergedOnly": True})
        self.close_scratch()
        index = self._index_of(name)
        if index is not None:
            self.activate(index)

    def show(self, name: str) -> None:
        """Make the document called `name` the active one, if it is open."""
        index = self._index_of(name)
        if index is not None:
            self.activate(index)

    def finish_paste(self, origin: DocState) -> None:
        self.close_scratch()
        self.activate(origin.index)

    # --- tidying

    def close_scratch(self) -> None:
        """Close the documents the companion opened, highest index first, and forget them."""
        names, self._scratch = self._scratch, []
        for name in reversed(names):
            index = self._index_of(name)
            if index is not None:
                self.client.execute("file.close", {"document": index, "save": "discard"})

    def restore(self, origin: DocState | None) -> None:
        """Leave PhotoCraft as the job found it: scratch documents closed, the person's document active."""
        self.close_scratch()
        if origin is not None and self._index_of(origin.name) is not None:
            self.activate(origin.index)
