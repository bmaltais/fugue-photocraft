"""Doors from PhotoCraft (#847 slice 4): Fugue's rows under PhotoCraft's Filter > Plug-ins.

PhotoCraft lets no client add a menu row, but it lets one install a WebAssembly filter (`plugin.install {data}`), and
an installed filter is a row of its own. Each door is a filter that changes nothing: picking it leaves one history
step named after it, which `Watcher.poll` finds, undoes (so one undo still undoes Fugue's work, not the door) and
returns. A filter with no parameters runs at once, with no dialog. PhotoCraft greys every filter, ours too, while the
active layer is not a pixel layer.

Plug-ins live as long as the PhotoCraft process, so they are installed again on every connection.
"""

from __future__ import annotations

import base64
import contextlib
import json
import time
from dataclasses import dataclass
from typing import Any

from .control import CallRefused, ControlClient
from .photocraft import document_key


@dataclass(frozen=True)
class Door:
    key: str  # "panel", or the name of the companion action it runs
    name: str  # the menu row, and the history step a pick leaves
    description: str


DOORS: tuple[Door, ...] = (
    Door("panel", "Fugue…", "Opens the Fugue panel."),
    Door("remove", "Fugue Remove", "Removes what the selection holds, with Fugue."),
    Door("select-subject", "Fugue Select Subject", "Selects the main subject, with Fugue."),
    Door("upscale", "Fugue Upscale", "Makes the picture larger, with Fugue."),
    Door("cutout", "Fugue Remove Background", "Cuts the subject out onto a layer of its own, with Fugue."),
)
BY_NAME = {door.name: door for door in DOORS}
ID_PREFIX = "io.github.bmaltais.fugue."


def plugin_id(door: Door) -> str:
    """PhotoCraft sorts the rows by plug-in id, so the id starts with the door's place in DOORS."""
    return f"{ID_PREFIX}{DOORS.index(door)}-{door.key}"


def manifest(door: Door) -> dict[str, Any]:
    return {
        "id": plugin_id(door),
        "name": door.name,
        "version": "1.0.0",
        "kind": "filter",
        "author": "Fugue",
        "description": door.description,
        "params": {},
    }


# --- the module: PhotoCraft's filter ABI v1 (docs/plugins.md), written out byte by byte


def _uleb(n: int) -> bytes:
    out = bytearray()
    while True:
        byte, n = n & 0x7F, n >> 7
        out.append(byte | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _sleb(n: int) -> bytes:
    out = bytearray()
    while True:
        byte, n = n & 0x7F, n >> 7
        if (n == 0 and not byte & 0x40) or (n == -1 and byte & 0x40):
            out.append(byte)
            return bytes(out)
        out.append(byte | 0x80)


def _vec(items: list[bytes]) -> bytes:
    return _uleb(len(items)) + b"".join(items)


def _section(number: int, body: bytes) -> bytes:
    return bytes([number]) + _uleb(len(body)) + body


def _name(text: str) -> bytes:
    return _uleb(len(text.encode())) + text.encode()


def _body(locals_: bytes, code: bytes) -> bytes:
    return _uleb(len(locals_ + code)) + locals_ + code


I32, I64, FUNC_TYPE, END = b"\x7f", b"\x7e", b"\x60", b"\x0b"
MANIFEST_AT = 16  # where the manifest's bytes sit in memory; the heap starts after them
MEMORY_BYTES = b"\x3f\x00\x41\x10\x74"  # memory.size << 16

# pc_alloc(size): a bump allocator over a global, growing memory as needed, 0 when it cannot.
ALLOC = (
    b"\x23\x00\x21\x01"  # ptr = heap
    b"\x20\x01\x20\x00\x6a\x41\x0f\x6a\x41\x70\x71\x24\x00"  # heap = (ptr + size + 15) & -16
    b"\x23\x00" + MEMORY_BYTES + b"\x4b"  # heap > memory bytes:
    b"\x04\x40"
    b"\x23\x00" + MEMORY_BYTES + b"\x6b\x41" + _sleb(0xFFFF) + b"\x6a\x41\x10\x76"  # pages short, rounded up
    b"\x40\x00\x41\x7f\x46"  # memory.grow(pages) == -1:
    b"\x04\x40\x41\x00\x0f\x0b"  # return 0
    b"\x0b"
    b"\x20\x01\x0b"  # return ptr
)


def module(door: Door) -> bytes:
    """A filter module with no imports whose `pc_filter` leaves the pixels as they are."""
    text = json.dumps(manifest(door), ensure_ascii=False, separators=(",", ":")).encode()
    heap = (MANIFEST_AT + len(text) + 15) & ~15
    types = _vec(
        [
            FUNC_TYPE + _vec([]) + _vec([I32]),  # pc_abi_version
            FUNC_TYPE + _vec([]) + _vec([I64]),  # pc_manifest
            FUNC_TYPE + _vec([I32]) + _vec([I32]),  # pc_alloc
            FUNC_TYPE + _vec([I32] * 8) + _vec([I32]),  # pc_filter
        ]
    )
    exports = _vec(
        [
            _name("memory") + b"\x02\x00",
            _name("pc_abi_version") + b"\x00\x00",
            _name("pc_manifest") + b"\x00\x01",
            _name("pc_alloc") + b"\x00\x02",
            _name("pc_filter") + b"\x00\x03",
        ]
    )
    code = _vec(
        [
            _body(_vec([]), b"\x41\x01" + END),
            _body(_vec([]), b"\x42" + _sleb((len(text) << 32) | MANIFEST_AT) + END),
            _body(_vec([b"\x01" + I32]), ALLOC),
            _body(_vec([]), b"\x41\x00" + END),
        ]
    )
    return (
        b"\x00asm\x01\x00\x00\x00"
        + _section(1, types)
        + _section(3, _vec([b"\x00", b"\x01", b"\x02", b"\x03"]))
        + _section(5, _vec([b"\x00\x01"]))  # one memory, one page to start
        + _section(6, _vec([I32 + b"\x01\x41" + _sleb(heap) + END]))  # the heap pointer
        + _section(7, exports)
        + _section(10, code)
        + _section(11, _vec([b"\x00\x41" + _sleb(MANIFEST_AT) + END + _uleb(len(text)) + text]))
    )


# --- talking to PhotoCraft


def install(client: ControlClient) -> None:
    for door in DOORS:
        client.execute("plugin.install", {"data": base64.b64encode(module(door)).decode()})


def remove(client: ControlClient) -> None:
    for door in DOORS:
        client.execute("plugin.remove", {"id": plugin_id(door)})


def notice(client: ControlClient, title: str, tone: str = "neutral") -> None:
    """A toast in PhotoCraft that hides itself after a few seconds. Title only: 0.24.3 draws a notice's other lines
    pale grey on white, where nobody can read them."""
    client.call("ui.notice.post", {"title": title, "tone": tone})


@dataclass(frozen=True)
class Look:
    """The active document as one poll saw it."""

    index: int
    name: str
    path: str | None
    revision: int
    history: tuple[str, ...]
    can_redo: bool

    @property
    def document(self) -> str:
        return document_key(self.index, self.name)

    def same_document(self, other: Look) -> bool:
        return (self.index, self.name, self.path) == (other.index, other.name, other.path)

    def new_door(self, before: Look) -> Door | None:
        """The door whose step is the one step recorded since `before`, in the same document, if any. A full history
        drops its oldest step as it grows."""
        if not (self.same_document(before) and self.history) or self.can_redo or self.history == before.history:
            return None
        if self.history != (before.history + self.history[-1:])[-len(self.history) :]:
            return None
        return BY_NAME.get(self.history[-1])


@dataclass(frozen=True)
class Pick:
    door: Door
    document: str  # Look.document


class Watcher:
    """Finds the door a person picked between two looks, and takes its step back off the history.

    Only a door step recorded between two looks at the same active document counts, never one that was already there
    (picked while nobody listened, or left by a crash) nor one brought back by Undo or a tab switch. A look that had
    something to redo cannot tell a pick from a Redo of a door step, so it starts nothing and asks for the pick again.

    The step goes with one `edit.undo`, never `history.deleteState`: in linear history that drops every later state, so
    a step the person made meanwhile would go too. The undone door step stays as the one thing to redo, a no-op that
    starts nothing (above). If the undo did not take off exactly that step, `edit.redo` puts back what it took.
    """

    def __init__(self, client: ControlClient) -> None:
        self.client = client
        self._last: Look | None = None
        self.changed_at = time.monotonic()  # when a look last saw the active document change

    def _look(self) -> Look | None:
        """The active document. `session.inspect` is the cheap call; `document.inspect` only when its revision moved."""
        try:
            session = self.client.execute("session.inspect", {})
            index = session.get("active")
            entry = next((d for d in session["documents"] if d["index"] == index), None)
            if entry is None:
                return None
            last = self._last
            key = (int(index), str(entry["name"]), entry.get("path"), int(entry["revision"]))
            if last and key == (last.index, last.name, last.path, last.revision):
                return last
            info = self.client.execute("document.inspect", {"document": key[0]})
        except CallRefused:  # the document closed meanwhile, or a modal dialog is open
            return None
        return Look(
            index=key[0],
            name=key[1],
            path=key[2],
            revision=int(info["revision"]),
            history=tuple(str(step) for step in info["history"]),
            can_redo=bool(info.get("canRedo", True)),
        )

    def poll(self) -> Pick | None:
        before, now = self._last, self._look()
        self._last = now
        if now is not before:
            self.changed_at = time.monotonic()
        if before is None or now is None or now is before:
            return None
        door = now.new_door(before)
        if door is None:
            return None
        if before.can_redo:
            with contextlib.suppress(CallRefused):
                notice(self.client, f"Pick {door.name} again to start it")
            return None
        return Pick(door, now.document) if self._take_back(now) else None

    def _take_back(self, picked: Look) -> bool:
        """Undo the door step of `picked`; True if that is what went. Else what went is redone and the pick dropped."""
        try:
            self.client.execute("edit.undo", {})
        except CallRefused:  # a job runs or a dialog is open: nothing changed, and the no-op step may stay
            return True
        after = self._look()
        if after and after.same_document(picked) and after.history == picked.history[:-1] and after.can_redo:
            self._last = after
            return True
        with contextlib.suppress(CallRefused):  # nothing to redo: a step the person made after the undo cleared it
            self.client.execute("edit.redo", {})
        self._last = None
        return False
