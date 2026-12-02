"""The document side: what the companion asks PhotoCraft to do, in terms of documents rather than calls."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .control import ControlClient, ControlError
from .crop import Box

SELECTION_CHANNEL = "fugue selection"


class DocumentMoved(Exception):
    """The person's document is not the one the job started on, or it was edited meanwhile."""


@dataclass(frozen=True)
class DocState:
    index: int
    name: str
    path: str | None
    revision: int
    history: tuple[str, ...]
    width: int
    height: int
    selection: Box | None

    @property
    def size(self) -> Box:
        return Box(0, 0, self.width, self.height)

    def moved_from(self, start: DocState) -> str | None:
        """Why the job must not paste here: this is another document, or the history moved. None if all is as it was."""
        if (self.index, self.name, self.path) != (start.index, start.name, start.path):
            return f"The active document is now {self.name}, not {start.name}."
        if self.revision != start.revision or self.history != start.history:
            return f"{start.name} was edited while Fugue worked."
        return None

    def one_step_after(self, start: DocState) -> bool:
        """Whether this is `start` plus exactly one new history step. A full history drops its oldest as it grows."""
        return bool(self.history) and self.history == (start.history + self.history[-1:])[-len(self.history) :]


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
            revision=int(info["revision"]),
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

    def _activate(self, index: int) -> None:
        self.client.execute("document.activate", {"document": index})

    # --- the hand-over out

    def hand_out(self, box: Box, whole: Box, picture: str, mask: str | None, tag: str) -> None:
        """Save the picture and, when the selection bounds the work, its mask, both cut to `box`, under the write root.

        The picture is a merged copy, so the person's layers are never touched. The selection is saved
        into the copy as a channel, the copy is cropped (a crop drops a plain selection but keeps
        channels), and the channel becomes a picture of its own. The active document is the person's again after.
        """
        origin = self.active()
        assert origin is not None
        copy = f"fugue-photocraft {tag} picture"
        mask_doc = f"fugue-photocraft {tag} mask"
        self._scratch += [copy, mask_doc]
        made = self.client.execute("image.duplicate", {"name": copy, "mergedOnly": True})  # the copy is now active
        if mask:
            # PhotoCraft 0.24's copy starts without the selection, so the person's document saves it into the copy
            # (as a channel, which a copy keeps), and only then is the copy the one worked on. 0.23 does the same.
            self._activate(origin.index)
            self.client.execute("select.saveSelection", {"name": SELECTION_CHANNEL, "document": int(made["document"])})
            self._activate(int(made["document"]))
        if box != whole:
            self.client.execute("image.crop", {"x": box.x, "y": box.y, "width": box.width, "height": box.height})
        self.client.call("app.save", {"path": self.subdir + picture})
        if mask:
            self.client.execute(
                "channel.duplicate", {"channel": SELECTION_CHANNEL, "document": "new", "name": mask_doc}
            )
            self.client.call("app.save", {"path": self.subdir + mask})
        self.close_scratch()
        self._activate(origin.index)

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

    def check_unmoved(self, origin: DocState) -> None:
        moved = self.inspect(origin.index).moved_from(origin)
        if moved:
            raise DocumentMoved(moved)

    def paste(
        self, origin: DocState, source: int, rows: list[dict[str, Any]], offset: tuple[int, int], key: str | None = None
    ) -> list[str]:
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
        self.client.execute("layer.copyToDocument", params)
        return [str(row.get("name", "")) for row in rows]

    def grow(self, origin: DocState, size: tuple[int, int], anchor: str, key: str) -> None:
        """Make the person's document `size` big, its picture held at `anchor`; the new area is transparent."""
        self._activate(origin.index)
        params = {
            "width": size[0],
            "height": size[1],
            "anchor": anchor,
            "extensionColor": "transparent",
            "coalesce": key,
        }
        self.client.execute("image.canvasSize", params)

    def undo(self, steps: int = 1) -> None:
        for _ in range(steps):
            self.client.execute("edit.undo", {})

    def open_as_new_document(self, source: int, name: str) -> None:
        """Make an unsaved document `name` of the open result, leave it active and close the result."""
        self._activate(source)
        self.client.execute("image.duplicate", {"name": name, "mergedOnly": True})
        self.close_scratch()
        index = self._index_of(name)
        if index is not None:
            self._activate(index)

    def finish_paste(self, origin: DocState) -> None:
        self.close_scratch()
        self._activate(origin.index)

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
            self._activate(origin.index)
