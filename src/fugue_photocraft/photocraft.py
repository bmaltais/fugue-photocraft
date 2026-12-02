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


class PhotoCraft:
    def __init__(self, client: ControlClient) -> None:
        self.client = client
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

    def hand_out(self, box: Box, whole: Box, picture: str, mask: str, tag: str) -> None:
        """Save the picture and the selection's mask, both cut to `box`, under the automation write root.

        The picture is a merged copy, so the person's layers are never touched. The copy carries the
        selection; it is saved as a channel, the copy is cropped (a crop drops a plain selection but keeps
        channels), and the channel becomes a picture of its own. The active document is the person's again after.
        """
        origin = self.active()
        assert origin is not None
        copy = f"fugue-photocraft {tag} picture"
        mask_doc = f"fugue-photocraft {tag} mask"
        self._scratch += [copy, mask_doc]
        self.client.execute("image.duplicate", {"name": copy, "mergedOnly": True})  # the copy is now active
        self.client.execute("select.saveSelection", {"name": SELECTION_CHANNEL})
        if box != whole:
            self.client.execute("image.crop", {"x": box.x, "y": box.y, "width": box.width, "height": box.height})
        self.client.call("app.save", {"path": picture})
        self.client.execute("channel.duplicate", {"channel": SELECTION_CHANNEL, "document": "new", "name": mask_doc})
        self.client.call("app.save", {"path": mask})
        self.close_scratch()
        self._activate(origin.index)

    # --- the hand-over back

    def hand_back(self, result: str, origin: DocState, offset: tuple[int, int]) -> list[str]:
        """Copy the layers Fugue made (all but the picture's own base layer) into the person's document.

        One `layer.copyToDocument` is one history step, mask included, so one undo takes it back.
        Returns the names of the layers pasted, top first.
        """
        opened = self.client.call("app.open", {"path": result})
        name = str(opened["name"])
        self._scratch.append(name)
        source = self._index_of(name)
        if source is None:
            raise ControlError(f"PhotoCraft did not keep {name} open.")
        rows = self.client.execute("layer.list", {"document": source, "flat": True})["layers"]
        pasted = [row for row in rows[:-1] if not row.get("depth")]  # top first; the last row is the base
        new = [row["id"] for row in pasted]
        if not new:
            raise ControlError("Fugue's result has no new layer.")
        moved = self.inspect(origin.index).moved_from(origin)
        if moved:
            raise DocumentMoved(moved)
        self.client.execute(
            "layer.copyToDocument",
            {"document": origin.index, "source": source, "layers": new, "offset": list(offset)},
        )
        self.close_scratch()
        self._activate(origin.index)
        return [str(row.get("name", "")) for row in pasted]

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
