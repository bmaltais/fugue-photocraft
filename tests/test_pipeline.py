import threading
import time

import pytest

from fugue_photocraft.actions import ACTIONS, Params
from fugue_photocraft.fugue import Fugue, words
from fugue_photocraft.job import State
from fugue_photocraft.pipeline import run_job

FILL = ACTIONS["fill"]
PROMPT = Params(prompt="a tall potted fern", seed=7)


def open_nook(world, selection=(520, 240, 200, 330), size=1024):
    return world.server.add_document("nook.jpg", size, size, list(selection) if selection else None)


def test_a_fill_pastes_one_layer_at_the_crops_offset_in_one_step(world):
    open_nook(world)
    world.server.psd_size = (712, 842)
    job = run_job(FILL, PROMPT, world.setup)
    assert job.state is State.DONE, job.reason
    pastes = world.server.called("engine.execute:layer.copyToDocument")
    assert len(pastes) == 1
    assert pastes[0]["document"] == 0 and pastes[0]["offset"] == [264, 0]  # the crop's origin in the picture
    nook = world.server.docs[0]
    assert nook["history"] == ["Open", "Copy layer"]  # one new history step: one undo
    assert nook["layers"][0]["name"] == "Fill 1" and nook["layers"][0]["hasMask"]


def test_the_hand_over_is_the_crop_and_its_mask_not_the_whole_picture(world):
    open_nook(world)
    run_job(FILL, PROMPT, world.setup)
    (crop,) = world.server.called("engine.execute:image.crop")
    assert crop == {"x": 264, "y": 0, "width": 712, "height": 842}
    assert len(world.server.called("engine.execute:select.saveSelection")) == 1


def test_a_selection_that_needs_the_whole_picture_is_not_cropped(world):
    open_nook(world, selection=(10, 10, 300, 300), size=400)
    world.server.psd_size = (400, 400)
    job = run_job(FILL, PROMPT, world.setup)
    assert job.state is State.DONE, job.reason
    assert world.server.called("engine.execute:image.crop") == []
    assert world.server.called("engine.execute:layer.copyToDocument")[0]["offset"] == [0, 0]


def rm_calls(world):
    return sum(1 for call in world.fugue_calls() if call[:3] == ["canvas", "rm", "canvas-1"])


def test_an_older_fugue_without_canvas_rm_does_not_fail_the_fill_and_is_told_once(world):
    (world.fugue_home / "rm_mode").write_text("old")
    open_nook(world)
    assert run_job(FILL, PROMPT, world.setup).state is State.DONE
    open_nook(world)
    assert run_job(FILL, PROMPT, world.setup).state is State.DONE
    assert rm_calls(world) == 2
    assert len([line for line in world.said if "cannot remove canvases" in line]) == 1


def test_fugue_gets_the_picture_the_mask_the_prompt_and_the_seed(world):
    open_nook(world)
    run_job(FILL, PROMPT, world.setup)
    imported, renamed, acted, exported, removed = world.fugue_calls()
    assert renamed[:5] == ["canvas", "layer", "rename", "canvas-1", "0"]
    assert imported[:3] == ["canvas", "import", str(world.exchange / imported[2].rsplit("/", 1)[1])]
    assert imported[2].endswith("-picture.png")
    assert acted[:4] == ["canvas", "act", "canvas-1", "generative-fill"]
    assert acted[acted.index("--prompt") + 1] == "a tall potted fern"
    assert acted[acted.index("--seed") + 1] == "7"
    assert acted[acted.index("--selection") + 1].endswith("-mask.png")
    assert "--wait" in acted and "--json" in acted
    assert exported[1] == "export" and exported[3].endswith("-result.psd")
    assert removed[:3] == ["canvas", "rm", "canvas-1"]


def test_photocraft_is_as_it_was_and_the_exchange_is_empty_after_a_job(world):
    open_nook(world)
    world.server.add_document("other.jpg", 50, 50)
    world.server.active = 0
    run_job(FILL, PROMPT, world.setup)
    assert world.server.names() == ["nook.jpg", "other.jpg"]
    assert world.server.active == 0
    assert list(world.exchange.iterdir()) == []


def test_no_selection_is_refused_before_anything_changes(world):
    open_nook(world, selection=None)
    job = run_job(FILL, PROMPT, world.setup)
    assert job.state is State.FAILED and "no selection" in job.reason.lower()
    assert world.fugue_calls() == []
    assert world.server.docs[0]["history"] == ["Open"]


def test_a_prompt_is_needed_where_the_action_needs_one(world):
    open_nook(world)
    job = run_job(ACTIONS["create"], Params(prompt="  "), world.setup)
    assert job.state is State.FAILED and "--prompt" in job.reason


def test_fill_needs_no_prompt(world):
    open_nook(world)
    assert run_job(FILL, Params(prompt="  "), world.setup).state is State.DONE


def test_no_open_document_is_a_plain_failure(world):
    job = run_job(FILL, PROMPT, world.setup)
    assert job.state is State.FAILED and "No document" in job.reason


def test_fugues_own_words_are_shown_when_it_fails(world):
    open_nook(world)
    (world.fugue_home / "mode").write_text("model_missing")
    job = run_job(FILL, PROMPT, world.setup)
    assert job.state is State.FAILED
    assert job.reason == "The model flux-2-klein is not on this machine. (Run fugue model get generative-fill)"
    assert rm_calls(world) == 1  # the canvas goes after a failed act too
    assert world.server.names() == ["nook.jpg"] and world.server.docs[0]["history"] == ["Open"]
    assert list(world.exchange.iterdir()) == []


class SwitchingFugue(Fugue):
    """A Fugue during whose export the person does something in PhotoCraft."""

    def __init__(self, inner: Fugue, during):
        super().__init__(inner.binary, echo=lambda line: None)
        self.during = during

    def run(self, args, **kwargs):
        data = super().run(args, **kwargs)
        if args[1] == "export":
            self.during()
        return data


def test_guard_another_document_active_means_nothing_is_pasted(world):
    open_nook(world)
    world.server.psd_size = (712, 842)

    def switch():
        world.server.add_document("holiday.jpg", 300, 300)

    world.setup.fugue = SwitchingFugue(world.setup.fugue, switch)
    job = run_job(FILL, PROMPT, world.setup)
    assert job.state is State.FAILED and job.code == "not_pasted"
    kept = list(world.results.iterdir())
    assert len(kept) == 1 and kept[0].suffix == ".psd" and job.saved_to == str(kept[0])
    # The first sentence is what Fugue shows; the kept file comes after it.
    assert job.reason == (
        "Fugue's result is ready, but another picture is open in PhotoCraft, so it was not pasted. "
        f"Fugue's result is kept in {kept[0]}."
    )
    assert world.server.called("engine.execute:layer.copyToDocument") == []
    assert world.server.active == 1  # the person's document is left where they put it
    assert list(world.exchange.iterdir()) == []


def test_guard_an_edit_elsewhere_in_the_document_still_pastes(world):
    open_nook(world)
    world.server.psd_size = (712, 842)
    world.setup.fugue = SwitchingFugue(world.setup.fugue, lambda: world.server.edit(0, "Delete Layer"))
    job = run_job(FILL, PROMPT, world.setup)
    assert job.state is State.DONE and job.code is None and job.saved_to is None
    assert len(world.server.called("engine.execute:layer.copyToDocument")) == 1
    assert world.server.docs[0]["history"][:2] == ["Open", "Delete Layer"] and len(world.server.docs[0]["history"]) == 3
    assert list(world.results.iterdir()) == []


def test_guard_a_resized_document_gets_nothing(world):
    open_nook(world)
    world.server.psd_size = (712, 842)

    def resize():
        world.server.docs[0]["height"] = 500
        world.server.edit(0, "Canvas Size")

    world.setup.fugue = SwitchingFugue(world.setup.fugue, resize)
    job = run_job(FILL, PROMPT, world.setup)
    assert job.state is State.FAILED and job.code == "not_pasted" and job.saved_to
    assert job.reason == (
        "Fugue's result is ready, but the picture changed size, so it was not pasted. "
        f"Fugue's result is kept in {job.saved_to}."
    )
    assert world.server.called("engine.execute:layer.copyToDocument") == []
    assert world.server.docs[0]["history"] == ["Open", "Canvas Size"]


def test_guard_a_closed_document_gets_nothing(world):
    open_nook(world)
    world.server.psd_size = (712, 842)

    def close():
        world.server.add_document("holiday.jpg", 300, 300)
        del world.server.docs[0]
        world.server.active = 0

    world.setup.fugue = SwitchingFugue(world.setup.fugue, close)
    job = run_job(FILL, PROMPT, world.setup)
    assert job.state is State.FAILED and job.code == "not_pasted" and job.saved_to
    assert job.reason.startswith("Fugue's result is ready, but the picture was closed, so it was not pasted. ")
    assert world.server.called("engine.execute:layer.copyToDocument") == []
    assert world.server.names() == ["holiday.jpg"]


def test_guard_with_nothing_left_open_says_the_picture_was_closed(world):
    open_nook(world)
    world.server.psd_size = (712, 842)
    world.setup.fugue = SwitchingFugue(world.setup.fugue, lambda: world.server.docs.clear())
    job = run_job(FILL, PROMPT, world.setup)
    assert job.state is State.FAILED and job.code == "not_pasted"
    assert job.reason.startswith("Fugue's result is ready, but the picture was closed, so it was not pasted. ")


@pytest.mark.real_fugue
def test_ctrl_c_cancels_fugue_and_leaves_the_document_as_it_was(world):
    open_nook(world)
    (world.fugue_home / "mode").write_text("slow")

    def interrupt():
        for _ in range(200):
            if (world.fugue_home / "started").exists():
                break
            time.sleep(0.05)
        world.setup.fugue.cancel()

    threading.Thread(target=interrupt).start()
    job = run_job(FILL, PROMPT, world.setup)
    assert job.state is State.CANCELLED
    assert (world.fugue_home / "interrupted").exists()  # Fugue got SIGINT
    assert rm_calls(world) == 1  # the canvas goes even though the person cancelled
    assert world.server.called("engine.execute:layer.copyToDocument") == []
    assert world.server.names() == ["nook.jpg"] and world.server.docs[0]["history"] == ["Open"]
    assert list(world.exchange.iterdir()) == []


def test_a_job_cancelled_before_it_starts_runs_nothing(world):
    open_nook(world)
    world.setup.fugue.cancel()
    job = run_job(FILL, PROMPT, world.setup)
    assert job.state is State.CANCELLED
    assert world.fugue_calls() == []
    assert world.server.names() == ["nook.jpg"]


def test_the_job_reports_how_long_each_part_took(world):
    open_nook(world)
    world.server.psd_size = (712, 842)
    job = run_job(FILL, PROMPT, world.setup)
    assert set(job.timings) == {"out", "fugue", "back"}


def test_a_second_job_starts_clean(world):
    open_nook(world)
    world.server.psd_size = (712, 842)
    run_job(FILL, PROMPT, world.setup)
    world.server.docs[0]["selection"] = [520, 240, 200, 330]
    job = run_job(FILL, Params(prompt="a cat", seed=1), world.setup)
    assert job.state is State.DONE, job.reason
    assert [len(world.server.docs[0]["layers"])] == [3]


def test_the_action_row_gives_the_prompt_and_seed_and_the_flow_adds_the_selection():
    assert FILL.fugue_args(PROMPT) == ["--prompt", "a tall potted fern", "--seed", "7"]
    assert FILL.fugue_args(Params(prompt="x")) == ["--prompt", "x"]


def test_only_a_single_runs_count_is_dropped_from_fugues_words():
    def reply(message):
        return {"ok": False, "errors": [{"code": "run_failed", "message": message, "hint": ""}]}

    # One run: "0 of 1" always, so it says nothing; what follows it (an Expand taken back) stays.
    assert words(reply("Out of memory. (0 of 1 run(s) finished.) The empty strip was taken back.")) == (
        "Out of memory. The empty strip was taken back."
    )
    # Variations: how many finished is news, and it stays.
    assert words(reply("Out of memory. (1 of 3 run(s) finished.)")) == "Out of memory. (1 of 3 run(s) finished.)"
    assert words(reply("Out of memory. (0 of 12 run(s) finished.)")) == "Out of memory. (0 of 12 run(s) finished.)"


class SwitchingOnActFugue(SwitchingFugue):
    """A Fugue during whose run the person does something in PhotoCraft (a select exports nothing)."""

    def run(self, args, **kwargs):
        data = Fugue.run(self, args, **kwargs)
        if args[1] == "act":
            self.during()
        return data


def test_guard_on_a_select_says_the_selection_is_as_it_was(world):
    open_nook(world)
    world.server.psd_size = (1024, 1024)

    def switch():
        world.server.add_document("holiday.jpg", 300, 300)

    world.setup.fugue = SwitchingOnActFugue(world.setup.fugue, switch)
    job = run_job(ACTIONS["select"], Params(prompt="the left flower pot"), world.setup)
    assert job.state is State.FAILED
    assert job.reason.startswith(
        "Fugue's result is ready, but another picture is open in PhotoCraft, so your selection is as it was. "
    )
    assert "pasted" not in job.reason and job.code == "not_pasted"
    assert world.server.called("engine.execute:select.loadSelection") == []
