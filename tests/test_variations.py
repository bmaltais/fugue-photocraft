"""Variations: `--count N` lands N results as one group in one history step; pick, keep and discard act on the job."""

import json
import time
from pathlib import Path

import fake_fugue
import pytest
from conftest import attach
from inprocess_fugue import FakeFugue

from fugue_photocraft import session
from fugue_photocraft.actions import ACTIONS, Params
from fugue_photocraft.cli import main
from fugue_photocraft.job import State
from fugue_photocraft.photocraft import in_variation_order, without_variation_suffix
from fugue_photocraft.pipeline import run_job
from fugue_photocraft.previews import Previews
from fugue_photocraft.variations import BAD_INDEX, MOVED, UNKNOWN_JOB, Declined, Store

FILL = ACTIONS["fill"]
SELECTION = [520, 240, 200, 330]


def result_of(count, *, shown=(True,)):
    """Fugue's result as PhotoCraft opens it: each variation above the one before, then the handed-over picture."""
    rows = [
        (f"Fill 1 ({n} of {count})", True, n <= len(shown) and shown[n - 1])
        for n in range(count, 0, -1)  # top first: the last variation is on top
    ]
    return [*rows, ("Picture", False)]


def open_nook(world, count=3, *, shown=(True,)):
    world.server.add_document("nook.jpg", 1024, 1024, SELECTION)
    world.server.psd_size = (712, 842)
    world.server.psd_layers = result_of(count, shown=shown)
    return world.server.docs[0]


def fill(world, count=3, seed=7):
    job = run_job(FILL, Params(prompt="a tall potted fern", seed=seed, count=count), world.setup)
    assert job.state is State.DONE, job.reason
    return job


class DuringExport(FakeFugue):
    """A Fugue during whose exports the person does something in PhotoCraft."""

    def __init__(self, inner: FakeFugue, during):
        super().__init__(inner.binary, echo=lambda line: None)
        self.during = during

    def run(self, args, **kwargs):
        data = super().run(args, **kwargs)
        if args[1] == "export":
            self.during()
        return data


def kept_jobs(world):
    """The jobs that have files kept: none once a job did not land or was ended."""
    return sorted(path.name for path in world.store.files.iterdir()) if world.store.files.exists() else []


def visible(world):
    """The group's members as the document has them, top first: (name, shown)."""
    doc = world.server.docs[0]
    group = next(layer for layer in doc["layers"] if layer["kind"] == "Group")
    return [(layer["name"], layer["visible"]) for layer in group["children"]]


# --- landing


@pytest.mark.real_fugue
def test_three_variations_land_as_one_group_in_one_step(world):
    doc = open_nook(world)
    job = fill(world)
    assert len(world.server.called("engine.execute:layer.copyToDocument")) == 1
    assert doc["history"] == ["Open", "Copy layer"]  # one step: one undo
    group = doc["layers"][0]
    assert (group["name"], group["kind"], len(group["children"])) == ("Generative Fill", "Group", 3)
    assert [each["hasMask"] for each in group["children"]] == [True, True, True]
    # the first variation is shown, the others hidden; Fugue stacks each above the one before
    assert visible(world) == [("Fill 1 (3 of 3)", False), ("Fill 1 (2 of 3)", False), ("Fill 1 (1 of 3)", True)]
    assert job.layer == "Generative Fill" and job.visible == 1
    assert [each["index"] for each in job.variations] == [1, 2, 3]


def test_one_undo_removes_the_whole_group(world):
    doc = open_nook(world)
    fill(world)
    world.setup.pc.activate(0)
    world.setup.pc.undo()
    assert doc["history"] == ["Open"] and [layer["name"] for layer in doc["layers"]] == ["Background"]


def test_the_variations_are_shown_and_hidden_even_when_fugue_left_them_all_shown(world):
    open_nook(world, shown=(True, True, True))
    fill(world)
    assert visible(world) == [("Fill 1 (3 of 3)", False), ("Fill 1 (2 of 3)", False), ("Fill 1 (1 of 3)", True)]


def test_fugue_gets_the_count_and_the_seed_it_counts_from(world):
    open_nook(world)
    fill(world, count=3, seed=7)
    act = next(call for call in world.fugue_calls() if call[:2] == ["canvas", "act"])
    assert act[act.index("--count") + 1] == "3" and act[act.index("--seed") + 1] == "7"


def test_each_variation_reports_its_seed(world):
    open_nook(world)
    job = fill(world, seed=7)
    assert [each["seed"] for each in job.variations] == [7, 8, 9]


def test_a_picture_of_each_variation_is_kept_for_the_picker(world):
    open_nook(world)
    job = fill(world)
    previews = [Path(each["preview"]) for each in job.variations]
    assert [path.name for path in previews] == ["preview-1.png", "preview-2.png", "preview-3.png"]
    assert all(path.read_bytes() == b"png" and path.parent == world.store.files / job.id for path in previews)
    sets = [call[4:] for call in world.fugue_calls() if call[:3] == ["canvas", "layer", "set"]]
    names = ["Fill 1 (1 of 3)", "Fill 1 (2 of 3)", "Fill 1 (3 of 3)"]
    # for each variation: every variation hidden, then that one shown, then the canvas saved
    assert sets[0] == [*names, "--visible", "false", "--json"]
    assert sets[1] == [names[0], "--visible", "true", "--json"]
    assert sets[3] == [names[1], "--visible", "true", "--json"]
    assert sets[5] == [names[2], "--visible", "true", "--json"]
    exports = [call for call in world.fugue_calls() if call[:2] == ["canvas", "export"] and call[3].endswith(".png")]
    assert len(exports) == 3 and all(call[call.index("--width") + 1] == "320" for call in exports)


def test_a_variation_whose_picture_fugue_cannot_make_has_a_null_preview(world):
    open_nook(world)
    (world.fugue_home / "layer_set_error").write_text("yes")
    job = fill(world)
    assert [each["preview"] for each in job.variations] == [None, None, None]


def test_the_job_keeps_fugues_result_and_a_record_until_it_is_ended(world):
    open_nook(world)
    job = fill(world)
    record = world.store.load(job.id)
    assert (
        Path(record.result).read_bytes() == b"psd"
        and record.before == ["Open"]
        and record.history
        == [
            "Open",
            "Copy layer",
        ]
    )
    assert list(world.exchange.iterdir()) == []  # the exchange folder is clean: the copies are in the cache


def test_a_count_of_one_is_what_it_was(world):
    doc = open_nook(world, count=1)
    world.server.psd_layers = [("Fill 1", True), ("Picture", False)]
    job = fill(world, count=1)
    assert doc["layers"][0]["name"] == "Fill 1" and doc["layers"][0]["kind"] == "Pixel"
    assert job.variations == [] and not world.store.jobs.exists() and not world.store.files.exists()
    act = next(call for call in world.fugue_calls() if call[:2] == ["canvas", "act"])
    assert "--count" not in act
    assert "coalesce" not in world.server.called("engine.execute:layer.copyToDocument")[0]


def test_fugue_making_fewer_variations_than_asked_fails_and_leaves_the_document_alone(world):
    doc = open_nook(world, count=2)
    job = run_job(FILL, Params(prompt="a fern", count=3), world.setup)
    assert job.state is State.FAILED and "2 new layers, not the 3" in (job.reason or "")
    assert doc["history"] == ["Open"] and kept_jobs(world) == []


def test_a_document_edited_while_fugue_worked_still_gets_the_variations_and_discard_keeps_the_edit(world):
    doc = open_nook(world)
    world.setup.fugue = DuringExport(
        world.setup.fugue, lambda: world.server.edit(0, "Brush") if len(doc["history"]) == 1 else None
    )
    job = run_job(FILL, Params(prompt="a fern", count=3), world.setup)
    assert job.state is State.DONE and len(job.variations) == 3
    assert doc["history"][:2] == ["Open", "Brush"] and len(doc["history"]) == 3
    world.variations().discard(job.id)
    assert doc["history"] == ["Open", "Brush"]  # the job's step goes, the person's edit stays


def test_a_document_resized_while_fugue_worked_gets_nothing_and_keeps_no_job(world):
    doc = open_nook(world)

    def resize():
        if len(doc["history"]) == 1:
            doc["width"] = 600
            world.server.edit(0, "Canvas Size")

    world.setup.fugue = DuringExport(world.setup.fugue, resize)
    job = run_job(FILL, Params(prompt="a fern", count=3), world.setup)
    assert job.state is State.FAILED and job.code == "not_pasted"
    assert (job.reason or "").startswith("Fugue's result is ready, but the picture changed size, so it was not pasted.")
    assert doc["history"] == ["Open", "Canvas Size"]
    assert world.server.called("engine.execute:layer.copyToDocument") == []
    assert kept_jobs(world) == [] and not world.store.jobs.exists()
    assert len(list(world.results.iterdir())) == 1  # Fugue's result is kept as it is for a fill of one


def test_variations_need_a_store(world):
    open_nook(world)
    world.setup.store = None
    job = run_job(FILL, Params(prompt="a fern", count=3), world.setup)
    assert job.state is State.FAILED and "place to keep" in (job.reason or "")


# --- the rules for a count


@pytest.mark.parametrize("count", [0, 5, -1])
def test_a_count_outside_one_to_four_is_refused_for_fill(world, count):
    open_nook(world)
    job = run_job(FILL, Params(prompt="a fern", count=count), world.setup)
    assert job.state is State.FAILED and "from 1 to 4" in (job.reason or "")
    assert world.fugue_calls() == []


def test_remove_makes_one_result(world):
    open_nook(world)
    job = run_job(ACTIONS["remove"], Params(count=2), world.setup)
    assert job.state is State.FAILED and "makes one result" in (job.reason or "")


def test_the_action_table_says_which_rows_take_a_count():
    rows = {name: action.as_json() for name, action in ACTIONS.items()}
    assert rows["fill"]["count"] == rows["create"]["count"] == rows["workflow"]["count"] == {"max": 4}
    assert all("count" not in row for name, row in rows.items() if name not in ("fill", "create", "workflow"))


# --- the order of variations


def test_variations_are_told_by_their_names_else_by_position():
    top_first = [{"name": "A (3 of 3)"}, {"name": "A (1 of 3)"}, {"name": "A (2 of 3)"}]
    assert [row["name"] for row in in_variation_order(top_first)] == ["A (1 of 3)", "A (2 of 3)", "A (3 of 3)"]
    renamed = [{"name": "x"}, {"name": "y"}, {"name": "z"}]
    assert [row["name"] for row in in_variation_order(renamed)] == ["z", "y", "x"]
    assert without_variation_suffix("Fill 1 (2 of 3)") == "Fill 1" and without_variation_suffix("Fill 1") == "Fill 1"


# --- pick


def test_pick_shows_one_variation_and_adds_no_history_step(world):
    doc = open_nook(world)
    job = fill(world)
    answer = world.variations().pick(job.id, 2)
    assert answer == {"event": "picked", "job": job.id, "visible": 2}
    assert visible(world) == [("Fill 1 (3 of 3)", False), ("Fill 1 (2 of 3)", True), ("Fill 1 (1 of 3)", False)]
    assert doc["history"] == ["Open", "Copy layer"]
    assert world.store.load(job.id).visible == 2
    world.variations().pick(job.id, 3)  # and again
    assert doc["history"] == ["Open", "Copy layer"]
    assert visible(world) == [("Fill 1 (3 of 3)", True), ("Fill 1 (2 of 3)", False), ("Fill 1 (1 of 3)", False)]
    world.setup.pc.undo()  # one undo still removes everything
    assert [layer["name"] for layer in doc["layers"]] == ["Background"]


def test_pick_selects_the_layer_it_shows(world):
    doc = open_nook(world)
    job = fill(world)
    world.variations().pick(job.id, 2)
    group = doc["layers"][0]
    assert doc["selected"] == [next(c["id"] for c in group["children"] if c["name"].startswith("Fill 1 (2"))]


def test_pick_still_works_after_the_person_clicked_a_layer(world):
    """A click on a layer is a new revision but no history: the guard looks at history, not at the revision."""
    open_nook(world)
    job = fill(world)
    world.setup.pc.client.execute("layer.select", {"layers": [world.server.docs[0]["layers"][-1]["id"]]})
    assert world.variations().pick(job.id, 2)["visible"] == 2


def test_a_photocraft_that_does_not_join_steps_adds_steps_and_discard_still_takes_all_back(world):
    doc = open_nook(world)
    world.server.coalesce = False
    job = fill(world)
    world.variations().pick(job.id, 2)
    assert len(doc["history"]) > 2  # the picks cost steps here
    assert world.store.load(job.id).history == doc["history"]  # the record follows
    world.variations().pick(job.id, 3)
    world.variations().discard(job.id)
    assert doc["history"] == ["Open"] and [layer["name"] for layer in doc["layers"]] == ["Background"]


def test_pick_of_a_variation_that_is_not_there(world):
    open_nook(world)
    job = fill(world)
    with pytest.raises(Declined) as refused:
        world.variations().pick(job.id, 4)
    assert refused.value.code == BAD_INDEX and "1 to 3" in str(refused.value)


# --- keep


def test_keep_one_leaves_that_variation_as_one_plain_masked_layer_in_one_step(world):
    doc = open_nook(world)
    job = fill(world)
    world.variations().pick(job.id, 3)
    answer = world.variations().keep(job.id, 2)
    assert answer == {"event": "kept", "job": job.id, "kept": [2], "layer": "Fill 1"}
    assert doc["history"] == ["Open", "Copy layer"]  # one step from before the job
    layers = doc["layers"]
    assert [(each["name"], each["kind"], each["hasMask"], each["visible"]) for each in layers[:-1]] == [
        ("Fill 1", "Pixel", True, True)
    ]
    assert world.server.pasted_at[-1] == [264, 0]  # where the crop sat
    world.setup.pc.undo()
    assert doc["history"] == ["Open"] and [layer["name"] for layer in doc["layers"]] == ["Background"]


def test_keep_one_asks_for_the_variation_by_its_name_in_the_result(world):
    open_nook(world)
    job = fill(world)
    world.variations().keep(job.id, 1)
    assert world.server.called("engine.execute:layer.setProps")  # shown in the scratch copy, so the layer lands shown
    assert world.server.names() == ["nook.jpg"]  # the scratch documents are closed again


def test_keep_one_ends_the_job(world):
    open_nook(world)
    job = fill(world)
    world.variations().keep(job.id, 2)
    assert not (world.store.jobs / f"{job.id}.json").exists() and not (world.store.files / job.id).exists()
    with pytest.raises(Declined) as refused:
        world.variations().pick(job.id, 1)
    assert refused.value.code == UNKNOWN_JOB
    assert list(world.exchange.iterdir()) == []


def test_keep_all_leaves_the_group_as_it_is_and_ends_the_job(world):
    doc = open_nook(world)
    job = fill(world)
    before = [dict(layer) for layer in doc["layers"]]
    answer = world.variations().keep(job.id, None)
    assert answer == {"event": "kept", "job": job.id, "kept": [1, 2, 3], "layer": "Generative Fill"}
    assert doc["history"] == ["Open", "Copy layer"] and [dict(layer) for layer in doc["layers"]] == before
    assert not (world.store.files / job.id).exists()


def test_a_keep_that_fails_after_the_undo_puts_the_job_back(world):
    doc = open_nook(world)
    job = fill(world)
    original = world.server._command

    def failing(command, params):
        if command == "layer.copyToDocument" and doc["history"] == ["Open"]:
            raise ValueError("PhotoCraft is busy")
        return original(command, params)

    world.server._command = failing
    with pytest.raises(Declined):
        world.variations().keep(job.id, 2)
    world.server._command = original
    assert doc["history"] == ["Open", "Copy layer"] and doc["layers"][0]["name"] == "Generative Fill"
    assert world.store.load(job.id).layers  # the job can be acted on again
    assert world.server.names() == ["nook.jpg"]


# --- discard


def test_discard_undoes_the_job(world):
    doc = open_nook(world)
    job = fill(world)
    world.variations().pick(job.id, 2)
    assert world.variations().discard(job.id) == {"event": "discarded", "job": job.id}
    assert doc["history"] == ["Open"] and [layer["name"] for layer in doc["layers"]] == ["Background"]
    assert not (world.store.files / job.id).exists()


# --- the guard


def refused(world, job, command="discard", **kwargs):
    with pytest.raises(Declined) as error:
        getattr(world.variations(), command)(job, **kwargs)
    return error.value


def test_a_document_edited_after_the_job_is_not_touched(world):
    doc = open_nook(world)
    job = fill(world)
    world.server.edit(0, "Brush")
    layers = [layer["name"] for layer in doc["layers"]]
    for command, args in (("pick", {"index": 2}), ("keep", {"which": 2}), ("discard", {})):
        error = refused(world, job.id, command, **args)
        assert error.code == MOVED and "changed after the fill" in str(error)
    assert doc["history"] == ["Open", "Copy layer", "Brush"] and [layer["name"] for layer in doc["layers"]] == layers
    assert world.store.load(job.id)  # the job is still there; the person may undo and try again


def test_another_active_document_is_not_touched(world):
    open_nook(world)
    job = fill(world)
    other = world.server.add_document("other.jpg", 100, 100)
    error = refused(world, job.id)
    assert error.code == MOVED and "other.jpg" in str(error) and "nook.jpg" in str(error)
    assert world.server.docs[other]["history"] == ["Open"]


def test_no_document_open(world):
    open_nook(world)
    job = fill(world)
    world.server.docs.clear()
    assert refused(world, job.id).code == MOVED


def test_variations_the_person_deleted_are_not_where_the_job_left_them(world):
    doc = open_nook(world)
    job = fill(world)
    doc["layers"][0]["children"].pop()  # not a history step in the fake: only the layers differ
    error = refused(world, job.id)
    assert error.code == MOVED and "no longer where" in str(error)


def test_a_job_that_is_not_there(world):
    open_nook(world)
    assert refused(world, "abcdef").code == UNKNOWN_JOB
    assert refused(world, "../../etc").code == UNKNOWN_JOB  # a job's name is six letters, never a path


def test_an_undo_that_does_not_reach_the_start_is_put_back(world):
    doc = open_nook(world)
    job = fill(world)
    record = world.store.load(job.id)
    record.before = ["Open", "Something else"]  # the record claims the job began later than it did
    world.store.save(record)
    error = refused(world, job.id)
    assert error.code == MOVED and "did not go back" in str(error)
    assert doc["history"] == ["Open", "Copy layer"]


def test_old_jobs_are_pruned(world):
    open_nook(world)
    job = fill(world)
    world.store.prune(now=time.time() + 23 * 3600)
    assert (world.store.jobs / f"{job.id}.json").exists()  # not yet a day
    world.store.prune(now=time.time() + 25 * 3600)
    assert not (world.store.jobs / f"{job.id}.json").exists() and not (world.store.files / job.id).exists()


def test_a_store_that_is_empty_prunes_nothing(tmp_path):
    Store(tmp_path / "none", tmp_path / "none-either").prune()


# --- previews of each variation


def test_progress_lines_say_which_variation_they_are_for(world):
    (world.fugue_home / "mode").write_text("previews")
    (world.fugue_home / "frames").write_text("2")
    open_nook(world, count=2)
    seen: list[tuple[dict, bytes]] = []

    def report(event):
        if event["event"] == "progress":
            seen.append((event, Path(event["preview"]).read_bytes()))

    world.setup.previews = Previews(world.setup.fugue, world.exchange, report)
    fill(world, count=2)
    assert [(e["variation"], e["variations"], e["step"], e["of"]) for e, _ in seen] == [
        (1, 2, 1, 2),
        (1, 2, 2, 2),
        (2, 2, 1, 2),
        (2, 2, 2, 2),
    ]
    assert [content for _, content in seen] == [b"run 1 frame 1", b"run 1 frame 2", b"run 2 frame 1", b"run 2 frame 2"]
    assert len({e["preview"] for e, _ in seen}) == 4
    assert list(world.exchange.iterdir()) == []  # the per-frame copies go with the job


# --- the command line


def cli(capsys, *argv):
    code = main(list(argv))
    out = capsys.readouterr().out
    return code, [json.loads(line) for line in out.splitlines()] if "--json" in argv else out


def fill_cli(capsys, *extra):
    code, events = cli(
        capsys, "run", "fill", "--prompt", "a tall potted fern", "--seed", "7", "--count", "3", *extra, "--json"
    )
    assert code == 0, events
    return events


def test_the_done_line_of_a_job_with_variations(env, world, capsys):
    attach(env, world.server)
    open_nook(world)
    events = fill_cli(capsys)
    done = events[-1]
    assert [e["event"] for e in events] == ["state", "state", "state", "done"]
    assert set(done) == {"event", "layer", "document", "seconds", "job", "visible", "variations"}
    assert done["layer"] == "Generative Fill" and done["visible"] == 1 and len(done["job"]) == 6
    assert [(v["index"], v["layer"], v["seed"]) for v in done["variations"]] == [
        (1, "Fill 1 (1 of 3)", 7),
        (2, "Fill 1 (2 of 3)", 8),
        (3, "Fill 1 (3 of 3)", 9),
    ]
    assert all(Path(v["preview"]).is_file() for v in done["variations"])


def test_the_done_line_of_a_single_result_is_unchanged(env, world, capsys):
    attach(env, world.server)
    open_nook(world, count=1)
    world.server.psd_layers = [("Fill 1", True), ("Picture", False)]
    code, events = cli(capsys, "fill", "--prompt", "a fern", "--json")
    assert code == 0 and set(events[-1]) == {"event", "layer", "document", "seconds"}


def test_fill_in_words_tells_how_to_choose(env, world, capsys):
    attach(env, world.server)
    open_nook(world)
    code, out = cli(capsys, "fill", "--prompt", "a fern", "--count", "3")
    assert code == 0 and "3 variations in one group" in out and "pick " in out and "discard " in out


@pytest.mark.real_fugue
def test_pick_keep_and_discard_from_the_command_line(env, world, capsys):
    attach(env, world.server)
    doc = open_nook(world)
    job = fill_cli(capsys)[-1]["job"]
    assert cli(capsys, "pick", job, "2", "--json") == (0, [{"event": "picked", "job": job, "visible": 2}])
    assert doc["history"] == ["Open", "Copy layer"]
    assert cli(capsys, "keep", job, "2", "--json") == (
        0,
        [{"event": "kept", "job": job, "kept": [2], "layer": "Fill 1"}],
    )
    assert doc["layers"][0]["name"] == "Fill 1"
    code, events = cli(capsys, "discard", job, "--json")
    assert code == 1 and events[0]["event"] == "failed" and events[0]["code"] == UNKNOWN_JOB  # it ended with the keep


def test_discard_from_the_command_line(env, world, capsys):
    attach(env, world.server)
    doc = open_nook(world)
    job = fill_cli(capsys)[-1]["job"]
    assert cli(capsys, "discard", job, "--json") == (0, [{"event": "discarded", "job": job}])
    assert doc["history"] == ["Open"]


def test_keep_all_is_the_default(env, world, capsys):
    attach(env, world.server)
    open_nook(world)
    job = fill_cli(capsys)[-1]["job"]
    code, out = cli(capsys, "keep", job)
    assert code == 0 and "all 3 variations stay" in out


def test_a_refusal_is_one_failed_line_with_a_code_and_exit_1(env, world, capsys):
    attach(env, world.server)
    open_nook(world)
    job = fill_cli(capsys)[-1]["job"]
    world.server.edit(0, "Brush")
    code, events = cli(capsys, "pick", job, "2", "--json")
    assert code == 1 and len(events) == 1 and events[0]["event"] == "failed" and events[0]["code"] == MOVED
    code, said = cli(capsys, "discard", job)
    assert code == 1 and said == ""  # the words go to stderr


def test_keep_wants_a_number_or_all(env, world, capsys):
    attach(env, world.server)
    open_nook(world)
    job = fill_cli(capsys)[-1]["job"]
    code, events = cli(capsys, "keep", job, "second", "--json")
    assert code == 1 and events[0]["code"] == BAD_INDEX


def test_a_job_that_is_not_a_job_from_the_command_line(env, world, capsys):
    attach(env, world.server)
    open_nook(world)
    code, events = cli(capsys, "pick", "nope", "1", "--json")
    assert code == 1 and events[0]["code"] == UNKNOWN_JOB


def test_without_photocraft_the_commands_fail_in_words(env, capsys):
    code, events = cli(capsys, "discard", "abcdef", "--json")
    assert code == 1 and events[0]["event"] == "failed" and events[0]["code"] == "failed"


def test_the_records_live_in_the_session_folders(env, world, capsys):
    attach(env, world.server)
    open_nook(world)
    job = fill_cli(capsys)[-1]["job"]
    assert (session.jobs_dir(env) / f"{job}.json").is_file()
    assert (session.variations_dir(env) / job / "result.psd").is_file()
    assert not (session.exchange_dir(env) / "x").exists()


def test_the_fake_fugue_is_asked_nothing_extra_for_one_result(env, world, capsys):
    attach(env, world.server)
    open_nook(world, count=1)
    world.server.psd_layers = [("Fill 1", True), ("Picture", False)]
    cli(capsys, "fill", "--prompt", "a fern", "--json")
    assert all(call[:3] != ["canvas", "layer", "set"] for call in fake_fugue.calls(env["fg_home"]))
