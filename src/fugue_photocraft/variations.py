"""Variations: what a job that made several results leaves behind, and what a person can do with it.

A job with `--count N` lands its N results as one group of masked layers in one history step, the first shown. The job
leaves a record (in the session's runtime folder) and, in the cache, Fugue's result and a picture of each variation.
Three commands act on the record, each only while the document is exactly as the job left it:

- `pick`: show one variation and hide the others. The visibility edits carry the job's `coalesce` key, so PhotoCraft
  joins them to the job's own history step: history does not grow, and one undo still removes everything.
- `keep`: one variation becomes a plain masked layer, as if the job had made only that one (the job is undone, and that
  layer is landed as one step). `keep all` leaves the group as it is and ends the job.
- `discard`: the job is undone.
"""

from __future__ import annotations

import contextlib
import json
import re
import shutil
import time
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .control import ControlError
from .job import Refused
from .photocraft import PhotoCraft, in_variation_order, without_variation_suffix

JOB_ID = re.compile(r"^[0-9a-f]{6}$")
KEEP_FOR = 24 * 3600.0  # seconds a record and its files are kept when nobody ends the job

# Why a command was refused, as a stable code for a program.
UNKNOWN_JOB = "unknown_job"  # there is no such job (it ended, or it is too old)
MOVED = "moved"  # the document is not as the job left it: another document, edited, or its layers changed
BAD_INDEX = "bad_index"  # no such variation
FAILED = "failed"  # PhotoCraft or a file would not do it


class Declined(Refused):
    """A command was refused. The message says why in words; `code` is the stable form."""

    def __init__(self, message: str, code: str = FAILED) -> None:
        super().__init__(message)
        self.code = code


@dataclass
class Record:
    job: str
    action: str
    group_name: str
    document: dict[str, Any]  # index, name, path of the person's document
    before: list[str]  # its history before the job
    history: list[str]  # its history as the job left it (a pick may change it, on a PhotoCraft that joins no steps)
    group: int  # the group's layer id
    layers: list[dict[str, Any]]  # per variation: index, id, name, preview, seed
    visible: int  # the variation that is shown
    key: str  # the job's history-step key
    base: str  # the name of the handed-over picture's layer in Fugue's result
    offset: list[int]  # where the handed-over picture sat in the document
    result: str  # Fugue's result, kept
    made: float = field(default_factory=time.time)

    def layer(self, index: int) -> dict[str, Any]:
        for each in self.layers:
            if each["index"] == index:
                return each
        raise Declined(f"There is no variation {index}: this job made 1 to {len(self.layers)}.", BAD_INDEX)


class Store:
    """The records of jobs that can still be acted on, and their files."""

    def __init__(self, jobs: Path, files: Path) -> None:
        self.jobs = jobs  # one JSON file per job; small, in the runtime folder
        self.files = files  # a folder per job: Fugue's result and the pictures of the variations

    def folder(self, job: str) -> Path:
        path = self.files / job
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        return path

    def save(self, record: Record) -> None:
        self.jobs.mkdir(mode=0o700, parents=True, exist_ok=True)
        target = self.jobs / f"{record.job}.json"
        partial = target.with_name(target.name + ".part")
        partial.write_text(json.dumps(asdict(record)))
        partial.replace(target)

    def load(self, job: str) -> Record:
        if not JOB_ID.match(job):
            raise Declined(
                f'"{job}" is not a job. A job is named by the six letters its `done` line gave.', UNKNOWN_JOB
            )
        try:
            return Record(**json.loads((self.jobs / f"{job}.json").read_text()))
        except (OSError, ValueError, TypeError):
            raise Declined(
                f"There is no job {job} to act on. It was ended, or it is more than a day old.", UNKNOWN_JOB
            ) from None

    def drop(self, job: str) -> None:
        """Forget the job and delete what it kept."""
        (self.jobs / f"{job}.json").unlink(missing_ok=True)
        shutil.rmtree(self.files / job, ignore_errors=True)

    def prune(self, now: float | None = None) -> None:
        """Drop what nobody ended in a day."""
        now = time.time() if now is None else now
        for folder in (self.jobs, self.files):
            if not folder.is_dir():
                continue
            for entry in folder.iterdir():
                with contextlib.suppress(OSError):
                    if JOB_ID.match(entry.stem) and now - entry.stat().st_mtime > KEEP_FOR:
                        self.drop(entry.stem)


class Variations:
    """pick, keep and discard on a PhotoCraft. `back` is the folder PhotoCraft opens files from."""

    def __init__(self, pc: PhotoCraft, store: Store, back: Path) -> None:
        self.pc = pc
        self.store = store
        self.back = back

    # --- the guard

    def _guard(self, record: Record) -> int:
        """The job's document is the active one and has not been touched since the job. Returns its index."""
        state = self.pc.active()
        document = record.document
        if state is None:
            raise Declined("No document is open in PhotoCraft.", MOVED)
        if (state.index, state.name, state.path) != (document["index"], document["name"], document["path"]):
            raise Declined(
                f"The active document is now {state.name}, not {document['name']}. Switch back to it.", MOVED
            )
        if list(state.history) != record.history:
            raise Declined(
                f"{document['name']} was changed after the fill, so its variations cannot be changed from here any "
                "more. PhotoCraft's own undo and layers still can.",
                MOVED,
            )
        inside = {int(row["id"]) for row in self.pc.members(state.index, record.group)}
        if inside != {int(each["id"]) for each in record.layers}:
            raise Declined("The variations are no longer where the fill put them.", MOVED)
        return state.index

    def _undo_job(self, record: Record, index: int) -> None:
        """Take the document back to before the job: every step the job and its picks took, and none else."""
        steps = len(self.pc.inspect(index).history) - len(record.before)
        self.pc.undo(steps)
        if list(self.pc.inspect(index).history) != record.before:
            self.pc.redo(steps)
            raise Declined("PhotoCraft did not go back to where the fill started, so nothing was changed.", MOVED)

    # --- the commands

    def pick(self, job: str, index: int) -> dict[str, Any]:
        record = self.store.load(job)
        chosen = record.layer(index)
        document = self._guard(record)
        try:
            self.pc.show_only(
                int(chosen["id"]), [int(each["id"]) for each in record.layers if each is not chosen], record.key
            )
            self.pc.select_layer(int(chosen["id"]))
        except ControlError as error:
            raise Declined(str(error)) from error
        record.history = list(self.pc.inspect(document).history)  # unchanged where PhotoCraft joins the steps
        record.visible = index
        self.store.save(record)
        return {"event": "picked", "job": job, "visible": index}

    def discard(self, job: str) -> dict[str, Any]:
        record = self.store.load(job)
        document = self._guard(record)
        try:
            self._undo_job(record, document)
        except ControlError as error:
            raise Declined(str(error)) from error
        self.store.drop(job)
        return {"event": "discarded", "job": job}

    def keep(self, job: str, which: int | None) -> dict[str, Any]:
        """`which` is a variation, or None for all of them."""
        record = self.store.load(job)
        chosen = record.layer(which) if which is not None else None
        document = self._guard(record)
        if chosen is None:
            self.store.drop(job)
            return {
                "event": "kept",
                "job": job,
                "kept": [each["index"] for each in record.layers],
                "layer": record.group_name,
            }
        kept = self.back / f"fp-keep-{job}.psd"
        try:
            shutil.copyfile(record.result, kept)
        except OSError as error:
            raise Declined(f"Fugue's result is no longer there to keep from ({error.strerror or error}).") from error
        try:
            name = self._land_one(record, chosen, document, kept.name)
        except ControlError as error:
            raise Declined(str(error)) from error
        finally:
            kept.unlink(missing_ok=True)
            self.pc.restore(None)
        self.store.drop(job)
        return {"event": "kept", "job": job, "kept": [chosen["index"]], "layer": name}

    def _land_one(self, record: Record, chosen: Mapping[str, Any], document: int, file: str) -> str:
        """Open Fugue's result, undo the job, paste the one variation as it is a fill of one. One history step."""
        pc = self.pc
        source = pc.open_result(file)
        rows = in_variation_order(pc.result_layers(source, record.base))
        if len(rows) != len(record.layers):
            raise Declined("Fugue's result no longer holds the variations it made.")
        row = rows[int(chosen["index"]) - 1]
        pc.activate(source)
        pc.show_only(int(row["id"]), [])
        pc.activate(document)
        self._undo_job(record, document)
        start = pc.inspect(document)
        name = without_variation_suffix(str(row.get("name", "")))
        try:
            pc.paste(start, source, [row], tuple(record.offset), None, name)
            if not pc.inspect(document).one_step_after(start):
                raise Declined("PhotoCraft made more than one history step, so nothing was changed.", MOVED)
        except (ControlError, Declined):
            # Back to the job as it was: its step is redone, a half-made paste (if any) is undone first.
            if len(pc.inspect(document).history) > len(start.history):
                pc.undo(1)
            pc.redo(len(record.history) - len(record.before))
            raise
        pc.finish_paste(start)
        return name
