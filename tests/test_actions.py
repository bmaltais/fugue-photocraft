"""The actions beyond fill: the list a program reads, each kind of result, and the refusals."""

import json

import fake_fugue
import pytest
from conftest import attach

from fugue_photocraft.actions import ACTIONS, Params, Placement
from fugue_photocraft.cli import main
from fugue_photocraft.job import State
from fugue_photocraft.photocraft import DocState
from fugue_photocraft.pipeline import run_job
from fugue_photocraft.results import RESULTS

SELECTION = [520, 240, 200, 330]


def row(**kwargs):
    base = {"seed": True, "inputs": [], "result": "layer"}
    return {**base, **kwargs}


MARGIN = {"name": "repaint_margin", "choices": [], "default": "0", "range": {"min": 0, "max": 50}, "advanced": True}
STRENGTH = {"name": "strength", "choices": [], "default": "100", "range": {"min": 10, "max": 100}, "advanced": True}
# A model file's name, listed by Fugue (not by the companion): "" is the action's own model.
MODEL = {"name": "model", "choices": [], "default": "", "model": True, "advanced": True}

CONTRACT = [
    row(
        name="fill",
        fugue_action="generative-fill",
        selection="required",
        prompt="optional",
        count={"max": 4},
        inputs=[STRENGTH, MARGIN, MODEL],
    ),
    row(name="remove", fugue_action="remove", selection="required", prompt="none", inputs=[MARGIN, MODEL]),
    row(
        name="expand",
        fugue_action="expand",
        selection="none",
        prompt="optional",
        result="grow",
        inputs=[
            {"name": "ratio", "choices": ["none", "original", "1:1", "5:4", "4:3", "3:2", "16:9"], "default": "none"},
            {
                "name": "orientation",
                "choices": ["landscape", "portrait"],
                "default": "landscape",
                "only_when": {"input": "ratio", "choices": ["5:4", "4:3", "3:2", "16:9"]},
            },
            {
                "name": "side",
                "choices": ["left", "right", "top", "bottom"],
                "default": "right",
                "only_when": {"input": "ratio", "choices": ["none"]},
            },
            {
                "name": "amount",
                "choices": ["25%", "50%"],
                "default": "25%",
                "only_when": {"input": "ratio", "choices": ["none"]},
            },
            MODEL,
        ],
    ),
    row(
        name="upscale",
        fugue_action="upscale",
        selection="none",
        prompt="none",
        seed=False,
        result="document",
        inputs=[
            {
                "name": "method",
                "choices": ["fast", "best"],
                "default": "fast",
                "fugue_actions": {"fast": "upscale", "best": "upscale-best-detail"},
            },
            {
                "name": "scale",
                "choices": ["2x", "4x"],  # what the default method offers: an older panel sends a valid one
                "default": "2x",
                "depends_on": {"input": "method", "choices": {"fast": ["2x", "4x"], "best": ["2x", "3x"]}},
            },
        ],
    ),
    row(
        name="cutout",
        fugue_action="remove-background-action",
        selection="optional",
        prompt="none",
        seed=False,
    ),
    row(
        name="select",
        fugue_action="select-words",
        selection="optional",
        prompt="required",
        seed=False,
        result="selection",
    ),
    row(
        name="select-subject",
        fugue_action="select-subject",
        selection="none",
        prompt="none",
        seed=False,
        result="selection",
    ),
    row(
        name="create",
        fugue_action="create",
        selection="optional",
        prompt="required",
        result="document",
        count={"max": 4},
        inputs=[
            {"name": "size", "choices": ["square", "landscape", "portrait"], "default": "square"},
            {
                "name": "result_as",
                "choices": ["image", "layer"],
                "default": "image",
                "fugue_actions": {"image": "create", "layer": "create-layer"},
                "results": {"image": "document", "layer": "layer"},
            },
            MODEL,
        ],
    ),
    # The route marker for the person's own workflows (`run workflow`): an older Fugue has no words for it and hides it.
    row(name="workflow", fugue_action="workflow", selection="optional", prompt="optional", count={"max": 4}),
]


def run(capsys, *argv):
    """`run ... --json`: the exit code, and stdout as parsed lines (every line must be JSON; nothing else is there)."""
    code = main(["run", *argv, "--json"])
    out = capsys.readouterr().out
    assert out == "" or out.endswith("\n")
    return code, [json.loads(line) for line in out.splitlines()]


def calls_of(where):
    """Fugue's calls: from a World (run_job) or from the env (the command line)."""
    return where.fugue_calls() if hasattr(where, "fugue_calls") else fake_fugue.calls(where["fg_home"])


def acted(where):
    return next(call for call in calls_of(where) if call[:2] == ["canvas", "act"])


def open_nook(world, selection=None, size=1024):
    return world.server.add_document("nook.jpg", size, size, selection)


# --- the list


def test_the_actions_list_is_the_contract_the_window_is_written_against(capsys):
    assert main(["actions", "--json"]) == 0
    out = capsys.readouterr().out
    assert out.count("\n") == 1 and json.loads(out) == CONTRACT


def test_every_action_has_a_handler_for_its_result():
    assert {action.result for action in ACTIONS.values()} <= set(RESULTS)


def test_the_actions_list_in_words(capsys):
    assert main(["actions"]) == 0
    out = capsys.readouterr().out
    assert (
        "expand: grow; selection none, prompt optional, ratio (none/original/1:1/5:4/4:3/3:2/16:9, default none)" in out
    )
    assert "side (left/right/top/bottom, default right)" in out


# --- layer results


def test_remove_pastes_one_masked_layer_and_sends_no_prompt(env, world, capsys):
    attach(env, world.server)
    open_nook(world, SELECTION)
    code, events = run(capsys, "remove", "--prompt", "ignored", "--seed", "5")
    assert code == 0 and events[-1]["event"] == "done" and events[-1]["layer"] == "Fill 1"
    assert events[-1]["document"] is None
    args = acted(env)
    assert args[3] == "remove" and "--prompt" not in args and args[args.index("--seed") + 1] == "5"
    assert "--selection" in args
    assert world.server.docs[0]["history"] == ["Open", "Copy layer"]


def test_remove_needs_a_selection(env, world, capsys):
    attach(env, world.server)
    open_nook(world)
    code, events = run(capsys, "remove")
    assert code == 1 and events[0]["event"] == "state" and events[-1]["event"] == "failed"
    assert "no selection" in events[-1]["reason"].lower() and calls_of(env) == []


def test_cutout_with_no_selection_works_on_the_whole_picture(env, world, capsys):
    attach(env, world.server)
    open_nook(world)
    world.server.psd_size = (1024, 1024)
    world.server.psd_layers = [("Cutout", True)]  # Fugue put the mask on the picture's own layer: that is the result
    code, events = run(capsys, "cutout")
    assert code == 0 and events[-1]["layer"] == "Cutout"
    args = acted(env)
    assert args[3] == "remove-background-action" and args[args.index("--layer") + 1] == "Cutout"
    assert "--selection" not in args and "--seed" not in args
    assert world.server.called("engine.execute:image.crop") == []
    assert world.server.called("engine.execute:select.saveSelection") == []
    assert world.server.docs[0]["history"] == ["Open", "Copy layer"]


def shown(doc):
    return [(layer["name"], layer["visible"]) for layer in doc["layers"]]


def test_a_cutout_hides_the_picture_under_it_and_one_undo_brings_it_back(world):
    nook = world.server.docs[open_nook(world)]
    world.server.docs[0]["layers"].insert(0, world.server._layer("Sky", "Pixel"))
    world.server.docs[0]["layers"].insert(0, world.server._layer("Notes", "Pixel", visible=False))
    world.server.psd_size = (1024, 1024)
    world.server.psd_layers = [("Cutout", True)]
    before = shown(nook)
    job = run_job(ACTIONS["cutout"], Params(), world.setup)
    assert job.state is State.DONE, job.reason
    # The background is gone at once: the cut-out is the only layer shown, the picture is kept, hidden, under it.
    assert shown(nook) == [("Cutout", True), ("Notes", False), ("Sky", False), ("Background", False)]
    assert nook["history"] == ["Open", "Copy layer"]
    world.server.press("edit.undo")
    assert shown(nook) == before and nook["history"] == ["Open"]


def test_a_cutout_that_photocraft_would_make_two_steps_is_undone_and_refused(world):
    nook = world.server.docs[open_nook(world)]
    world.server.coalesce = False
    world.server.psd_size = (1024, 1024)
    world.server.psd_layers = [("Cutout", True)]
    job = run_job(ACTIONS["cutout"], Params(), world.setup)
    assert job.state is State.FAILED and "two history steps" in job.reason
    assert shown(nook) == [("Background", True)] and nook["history"] == ["Open"]
    assert world.server.names() == ["nook.jpg"]


def test_cutout_with_a_selection_hands_over_that_area_and_its_context(env, world, capsys):
    attach(env, world.server)
    open_nook(world, SELECTION)
    world.server.psd_size = (712, 842)
    world.server.psd_layers = [("Cutout", True)]
    code, events = run(capsys, "cutout")
    assert code == 0 and events[-1]["layer"] == "Cutout"
    # The selection and 256 px around it: Fugue reads the context, and a selection that fills the hand-over is refused.
    assert world.server.called("engine.execute:image.crop") == [{"x": 264, "y": 0, "width": 712, "height": 842}]
    assert "--selection" in acted(env)
    assert world.server.pasted_at == [[264, 0]]


# --- create: a picture from words, as a new image or a layer


def test_create_opens_a_new_image_and_reads_nothing_of_the_picture_or_its_selection(env, world, capsys):
    attach(env, world.server)
    open_nook(world, SELECTION)  # a new image is not made in the selection
    world.server.psd_size = (1216, 832)
    code, events = run(
        capsys, "create", "--prompt", "a red barn  in a field", "--input", "size=landscape", "--seed", "3"
    )
    assert code == 0 and events[-1]["layer"] is None and events[-1]["document"] == "a red barn in a field"
    assert "documents" not in events[-1] and "variations" not in events[-1]
    args = acted(env)
    assert args[3] == "create" and args[args.index("--prompt") + 1] == "a red barn  in a field"
    assert args[args.index("--set") + 1] == "size=Landscape" and args[args.index("--seed") + 1] == "3"
    assert "--selection" not in args and "--count" not in args
    calls = calls_of(env)
    assert [c[:2] for c in calls if c[1] in ("import", "new")] == [["canvas", "new"]]  # no picture was sent
    assert world.server.called("engine.execute:image.duplicate") == [  # only the result becomes a document
        {"name": "a red barn in a field", "mergedOnly": True}
    ]
    assert world.server.called("engine.execute:select.saveSelection") == []
    assert world.server.names() == ["nook.jpg", "a red barn in a field"] and world.server.active == 1
    nook = world.server.docs[0]
    assert nook["history"] == ["Open"] and nook["selection"] == SELECTION
    assert sorted(c[2] for c in calls if c[1] == "rm") == ["canvas-1", "canvas-2"]
    assert list(world.exchange.iterdir()) == []


def test_a_long_prompt_names_the_document_by_its_first_words():
    named = ACTIONS["create"].title("nook.jpg", Params(prompt="a very long description of a small red barn in a field"))
    assert named == "a very long description of a small red…"
    assert ACTIONS["create"].title("nook.jpg", Params(prompt="x" * 60)) == "x" * 40 + "…"
    assert ACTIONS["create"].title("nook.jpg", Params(prompt="short")) == "short"


def test_create_as_a_layer_with_no_selection_covers_the_picture(env, world, capsys):
    attach(env, world.server)
    open_nook(world, size=1024)
    world.server.psd_size = (1024, 1024)
    world.server.psd_layers = [("Create", True), ("Picture", False)]
    code, events = run(capsys, "create", "--prompt", "a barn", "--input", "result_as=layer")
    assert code == 0 and events[-1]["layer"] == "Create" and events[-1]["document"] is None
    args = acted(env)
    assert args[3] == "create-layer" and "--selection" not in args and "result_as=layer" not in args
    assert next(c for c in calls_of(env) if c[1] == "new")[2:4] == ["--size", "1024x1024"]  # the whole picture's shape
    assert world.server.called("engine.execute:image.duplicate") == []  # nothing to hand over: no copy, no save
    assert world.server.called("app.save") == []
    assert world.server.docs[0]["history"] == ["Open", "Copy layer"] and world.server.pasted_at == [[0, 0]]
    assert list(world.exchange.iterdir()) == []


def test_create_as_a_layer_hands_over_only_the_selections_shape(env, world, capsys):
    attach(env, world.server)
    open_nook(world, SELECTION)
    world.server.psd_size = (200, 330)
    world.server.psd_layers = [("Create", True), ("Picture", False)]
    code, events = run(capsys, "create", "--prompt", "a barn", "--input", "result_as=layer", "--input", "size=portrait")
    assert code == 0 and events[-1]["layer"] == "Create"
    args = acted(env)
    assert args[3] == "create-layer" and "--selection" in args and args[args.index("--set") + 1] == "size=Portrait"
    # Exactly the selection's box, no context round it: the picture itself is not saved, only its mask.
    assert world.server.called("engine.execute:image.crop") == [{"x": 520, "y": 240, "width": 200, "height": 330}]
    assert next(c for c in calls_of(env) if c[1] == "new")[2:4] == ["--size", "200x330"]
    assert len(world.server.called("app.save")) == 1 and world.server.pasted_at == [[520, 240]]
    assert world.server.docs[0]["history"] == ["Open", "Copy layer"]
    assert list(world.exchange.iterdir()) == []


def test_create_variations_as_new_images_open_one_each_with_the_first_in_front(env, world, capsys):
    attach(env, world.server)
    open_nook(world)
    code, events = run(capsys, "create", "--prompt", "a barn", "--count", "2", "--seed", "5")
    assert code == 0
    done = events[-1]
    assert done["document"] == "a barn (1 of 2)" and done["documents"] == ["a barn (1 of 2)", "a barn (2 of 2)"]
    assert "variations" not in done and "job" not in done  # nothing to pick from: each is its own picture
    assert world.server.names() == ["nook.jpg", "a barn (1 of 2)", "a barn (2 of 2)"] and world.server.active == 1
    args = acted(env)
    assert args[args.index("--count") + 1] == "2"
    exports = [c[2] for c in calls_of(env) if c[1] == "export"]
    assert exports == ["canvas-2", "canvas-3"]  # each variation's canvas
    assert sorted(c[2] for c in calls_of(env) if c[1] == "rm") == ["canvas-1", "canvas-2", "canvas-3"]
    assert world.server.docs[0]["history"] == ["Open"] and list(world.exchange.iterdir()) == []


def test_create_variations_as_layers_land_as_one_group(env, world, capsys):
    attach(env, world.server)
    open_nook(world)
    world.server.psd_size = (1024, 1024)
    world.server.psd_layers = [("Create (2 of 2)", True, False), ("Create (1 of 2)", True, True), ("Picture", False)]
    code, events = run(capsys, "create", "--prompt", "a barn", "--count", "2", "--input", "result_as=layer")
    assert code == 0
    done = events[-1]
    assert done["layer"] == "Create" and [v["layer"] for v in done["variations"]] == [
        "Create (1 of 2)",
        "Create (2 of 2)",
    ]
    assert "documents" not in done and done["job"]
    assert len(world.server.docs[0]["history"]) == 2  # Open, and one step for the group


def test_a_created_layer_variation_is_kept_where_the_selection_was(world):
    """pick, keep and discard are the job's, whatever made the group: the kept layer lands in the selection's box."""
    world.server.add_document("nook.jpg", 1024, 1024, SELECTION)
    world.server.psd_size = (200, 330)
    world.server.psd_layers = [("Create (2 of 2)", True, False), ("Create (1 of 2)", True, True), ("Picture", False)]
    params = Params(prompt="a barn", count=2, inputs={"result_as": "layer"})
    job = run_job(ACTIONS["create"], params, world.setup)
    assert job.state is State.DONE and job.layer == "Create" and len(job.variations) == 2
    assert world.server.pasted_at == [[520, 240]]
    answer = world.variations().keep(job.id, 2)
    assert answer == {"event": "kept", "job": job.id, "kept": [2], "layer": "Create"}
    assert world.server.pasted_at[-1] == [520, 240]
    assert world.server.docs[0]["history"] == ["Open", "Copy layer"]


def test_what_a_run_asks_of_the_selection_follows_its_result():
    create = ACTIONS["create"]
    assert create.selection_for(Params()) == "none"  # a new image
    assert create.selection_for(Params(inputs={"result_as": "layer"})) == "optional"
    assert create.result_for(Params()) == "document"
    assert create.result_for(Params(inputs={"result_as": "layer"})) == "layer"
    assert (
        ACTIONS["fill"].selection_for(Params()) == "required" and ACTIONS["upscale"].selection_for(Params()) == "none"
    )
    assert create.action_for(Params()) == "create"
    assert create.action_for(Params(inputs={"result_as": "layer"})) == "create-layer"


def test_create_needs_words_and_takes_no_more_than_four_variations(env, world, capsys):
    attach(env, world.server)
    open_nook(world)
    code, events = run(capsys, "create")
    assert code == 1 and "needs a prompt" in events[-1]["reason"] and calls_of(env) == []
    code, events = run(capsys, "create", "--prompt", "a barn", "--count", "5")
    assert code == 1 and events[-1]["reason"] == "--count is a number from 1 to 4, not 5."
    code, events = run(capsys, "create", "--prompt", "a barn", "--input", "size=wide")
    assert code == 1 and events[-1]["reason"] == 'Size must be one of square, landscape, portrait, not "wide".'
    code, events = run(capsys, "create", "--prompt", "a barn", "--input", "result_as=window")
    assert code == 1 and events[-1]["reason"] == 'Result_as must be one of image, layer, not "window".'


# --- grow


def test_expand_grows_the_document_and_pastes_the_new_area_in_one_step(env, world, capsys):
    attach(env, world.server)
    open_nook(world, SELECTION)  # the selection is not what expand works on
    world.server.psd_size = (1280, 1024)
    world.server.psd_layers = [("Expand", True), ("Picture", False), ("Expanded area", False)]
    code, events = run(capsys, "expand", "--input", "side=right", "--input", "amount=25%", "--seed", "3")
    assert code == 0
    assert events[-1]["layer"] == "Expand" and events[-1]["document"] is None
    nook = world.server.docs[0]
    assert (nook["width"], nook["height"]) == (1280, 1024)
    assert nook["history"] == ["Open", "Canvas Size"]  # the resize and the paste are one step
    assert [layer["name"] for layer in nook["layers"][:1]] == ["Expand"] and len(nook["layers"]) == 2
    assert world.server.anchors == ["left"] and world.server.pasted_at == [[0, 0]]
    args = acted(env)
    assert args[3] == "expand" and args[args.index("--expand") + 1] == "right"
    assert args[args.index("--percent") + 1] == "25" and args[args.index("--seed") + 1] == "3"
    assert "--selection" not in args and "--prompt" not in args
    assert world.server.called("engine.execute:image.crop") == []


def test_expand_to_a_shape_sends_the_ratio_not_the_side_and_holds_the_picture_in_the_middle(env, world, capsys):
    attach(env, world.server)
    open_nook(world)
    world.server.psd_size = (1824, 1024)  # a shape grows the same on both sides
    world.server.psd_layers = [("Expand", True), ("Picture", False), ("Expanded area", False)]
    code, events = run(
        capsys, "expand", "--input", "ratio=16:9", "--input", "orientation=portrait", "--input", "side=left"
    )
    assert code == 0 and events[-1]["layer"] == "Expand"
    args = acted(env)
    assert args[args.index("--ratio") + 1] == "16:9" and args[args.index("--orientation") + 1] == "portrait"
    assert "--expand" not in args and "--percent" not in args  # the side and the amount are for one side
    assert world.server.anchors == ["center"] and world.server.pasted_at == [[0, 0]]
    nook = world.server.docs[0]
    assert (nook["width"], nook["height"]) == (1824, 1024) and nook["history"] == ["Open", "Canvas Size"]


@pytest.mark.parametrize("value", ["original", "1:1"])
def test_a_shape_with_one_way_round_sends_no_orientation(env, world, capsys, value):
    attach(env, world.server)
    open_nook(world)
    world.server.psd_size = (1280, 1280)
    assert run(capsys, "expand", "--input", f"ratio={value}", "--input", "orientation=portrait")[0] == 0
    args = acted(env)
    assert args[args.index("--ratio") + 1] == value and "--orientation" not in args and "--expand" not in args


def test_one_side_sends_the_side_and_the_amount_and_no_ratio(env, world, capsys):
    attach(env, world.server)
    open_nook(world)
    world.server.psd_size = (1280, 1024)
    assert run(capsys, "expand", "--input", "ratio=none", "--input", "side=left", "--input", "amount=50%")[0] == 0
    args = acted(env)
    assert "--ratio" not in args and "--orientation" not in args
    assert args[args.index("--expand") + 1] == "left" and args[args.index("--percent") + 1] == "50"


def test_a_ratio_that_is_not_offered_is_refused_in_words(env, world, capsys):
    attach(env, world.server)
    open_nook(world)
    code, events = run(capsys, "expand", "--input", "ratio=7:5")
    assert (
        code == 1
        and events[-1]["reason"] == 'Ratio must be one of none, original, 1:1, 5:4, 4:3, 3:2, 16:9, not "7:5".'
    )
    assert calls_of(env) == []


def test_one_undo_restores_the_size_and_the_layers(env, world, capsys):
    attach(env, world.server)
    open_nook(world)
    world.server.psd_size = (1024, 1280)
    world.server.psd_layers = [("Expand", True), ("Picture", False)]
    before = [layer["name"] for layer in world.server.docs[0]["layers"]]
    assert run(capsys, "expand", "--input", "side=top", "--input", "amount=25%")[0] == 0
    assert world.server.anchors == ["bottom"]  # the picture is held at the edge opposite the new area
    assert world.server.docs[0]["height"] == 1280
    world.server._command("edit.undo", {})
    nook = world.server.docs[0]
    assert (nook["width"], nook["height"]) == (1024, 1024)
    assert [layer["name"] for layer in nook["layers"]] == before and nook["history"] == ["Open"]


def test_an_anchor_for_each_side(world):
    for side, anchor in {"left": "right", "right": "left", "top": "bottom", "bottom": "top"}.items():
        world.server.anchors.clear()
        open_nook(world)
        world.server.psd_size = (1280, 1280)
        job = run_job(ACTIONS["expand"], Params(inputs={"side": side}), world.setup)
        assert job.state is State.DONE, job.reason
        assert world.server.anchors == [anchor]


def test_a_photocraft_that_would_make_two_steps_is_undone_and_refused(world):
    open_nook(world)
    world.server.coalesce = False
    world.server.psd_size = (1280, 1024)
    job = run_job(ACTIONS["expand"], Params(), world.setup)
    assert job.state is State.FAILED and "two history steps" in job.reason
    nook = world.server.docs[0]
    assert (nook["width"], nook["height"]) == (1024, 1024) and nook["history"] == ["Open"]
    assert [layer["name"] for layer in nook["layers"]] == ["Background"]
    assert world.server.names() == ["nook.jpg"]


def test_a_result_that_did_not_grow_changes_nothing(world):
    open_nook(world)
    world.server.psd_size = (1024, 1024)
    job = run_job(ACTIONS["expand"], Params(), world.setup)
    assert job.state is State.FAILED and "not bigger" in job.reason
    assert world.server.docs[0]["history"] == ["Open"] and world.server.names() == ["nook.jpg"]


def _during_export(world, during) -> None:
    original = world.setup.fugue.run

    def run(args, on_line=None):
        if args[:2] == ["canvas", "export"]:
            during()
        return original(args, on_line=on_line)

    world.setup.fugue.run = run


def test_an_edit_while_fugue_works_still_grows_in_one_step(world):
    open_nook(world)
    world.server.psd_size = (1280, 1024)
    _during_export(world, lambda: world.server.edit(0, "Brush"))
    job = run_job(ACTIONS["expand"], Params(), world.setup)
    assert job.state is State.DONE
    assert world.server.docs[0]["width"] == 1280 and world.server.docs[0]["history"] == ["Open", "Brush", "Canvas Size"]


def test_a_resize_while_fugue_works_means_nothing_grows(world):
    open_nook(world)
    world.server.psd_size = (1280, 1024)

    def resize():
        world.server.docs[0]["width"] = 900
        world.server.edit(0, "Image Size")

    _during_export(world, resize)
    job = run_job(ACTIONS["expand"], Params(), world.setup)
    assert job.state is State.FAILED and job.code == "not_pasted" and job.saved_to
    assert job.reason.startswith("Fugue's result is ready, but the picture changed size, so it was not pasted. ")
    assert world.server.docs[0]["width"] == 900 and world.server.docs[0]["history"] == ["Open", "Image Size"]


# --- document


def test_upscale_opens_a_new_document_and_leaves_the_original_alone(env, world, capsys):
    attach(env, world.server)
    open_nook(world, SELECTION)
    world.server.psd_size = (2048, 2048)
    code, events = run(capsys, "upscale", "--input", "scale=4x", "--seed", "9", "--prompt", "ignored")
    assert code == 0
    assert events[-1]["layer"] is None and events[-1]["document"] == "nook.jpg (upscaled 4x)"
    assert world.server.names() == ["nook.jpg", "nook.jpg (upscaled 4x)"]
    nook = world.server.docs[0]
    assert nook["history"] == ["Open"] and nook["width"] == 1024 and nook["selection"] == SELECTION
    assert world.server.active == 1  # the new document is the one in front
    args = acted(env)
    assert args[3] == "upscale" and args[args.index("--set") + 1] == "scale=4x"
    assert "--seed" not in args and "--prompt" not in args and "--selection" not in args
    calls = calls_of(env)
    assert next(c for c in calls if c[1] == "export")[2] == "canvas-2"  # the new canvas, not the picture's
    assert sorted(c[2] for c in calls if c[1] == "rm") == ["canvas-1", "canvas-2"]
    assert list(world.exchange.iterdir()) == []


def test_upscale_defaults_to_2x(world):
    open_nook(world)
    job = run_job(ACTIONS["upscale"], Params(), world.setup)
    assert job.state is State.DONE and job.document == "nook.jpg (upscaled 2x)"
    assert "scale=2x" in acted(world)


def test_upscale_best_detail_runs_the_other_fugue_action_with_its_own_scales(env, world, capsys):
    attach(env, world.server)
    open_nook(world)
    world.server.psd_size = (3072, 3072)
    code, events = run(capsys, "upscale", "--input", "method=best", "--input", "scale=3x")
    assert code == 0 and events[-1]["document"] == "nook.jpg (upscaled 3x)"
    args = acted(env)
    assert args[3] == "upscale-best-detail" and args[args.index("--set") + 1] == "scale=3x"
    assert "method=best" not in args  # the method picks the action; Fugue's action has no such input


def test_each_method_refuses_the_other_ones_scale():
    for method, scale, offered in (("fast", "3x", "2x, 4x"), ("best", "4x", "2x, 3x")):
        inputs = {"method": method, "scale": scale}
        wanted = f'Scale must be one of {offered}, not "{scale}".'
        assert ACTIONS["upscale"].problems(Params(inputs=inputs), False) == wanted
    assert 'Method must be one of fast, best, not "slow"' in ACTIONS["upscale"].problems(
        Params(inputs={"method": "slow"}), False
    )


def test_a_row_without_a_method_runs_its_own_action():
    assert ACTIONS["upscale"].action_for(Params()) == "upscale"  # fast is the default
    assert ACTIONS["upscale"].action_for(Params(inputs={"method": "best"})) == "upscale-best-detail"
    assert ACTIONS["expand"].action_for(Params()) == "expand"


def test_upscale_works_even_when_the_original_was_edited_meanwhile(world):
    open_nook(world)
    original = world.setup.fugue.run

    def edit_then_run(args, on_line=None):
        if args[:2] == ["canvas", "export"]:
            world.server.edit(0, "Brush")
        return original(args, on_line=on_line)

    world.setup.fugue.run = edit_then_run
    job = run_job(ACTIONS["upscale"], Params(), world.setup)
    assert job.state is State.DONE  # nothing is pasted into the original, so there is nothing to protect


# --- refusals and words


def test_a_bad_input_value_is_a_failed_line_in_plain_words(env, world, capsys):
    attach(env, world.server)
    open_nook(world)
    code, events = run(capsys, "expand", "--input", "side=up")
    assert code == 1 and events[0]["event"] == "state" and events[-1]["event"] == "failed"
    assert events[-1]["reason"] == 'Side must be one of left, right, top, bottom, not "up".'
    assert events[-1]["saved_to"] is None and calls_of(env) == []


def test_an_unknown_input_is_refused_and_says_what_there_is(env, world, capsys):
    attach(env, world.server)
    open_nook(world)
    code, events = run(capsys, "expand", "--input", "width=3")
    assert (
        code == 1
        and events[-1]["reason"]
        == 'Expand has no input "width". Its inputs are ratio, orientation, side, amount, model.'
    )
    world.server.docs[0]["selection"] = SELECTION
    code, events = run(capsys, "remove", "--input", "x=1")
    assert code == 1 and events[-1]["reason"] == 'Remove has no input "x". Its inputs are repaint_margin, model.'


def test_a_repaint_margin_reaches_fugue_as_its_input_and_the_default_is_not_sent(env, world, capsys):
    attach(env, world.server)
    open_nook(world, SELECTION)
    for argv in (
        ("fill", "--prompt", "a fern", "--input", "repaint_margin=20"),
        ("fill", "--prompt", "a fern", "--input", "repaint_margin=0"),
        ("remove", "--input", "repaint_margin=7"),
    ):
        assert run(capsys, *argv)[0] == 0
    acts = [call for call in calls_of(env) if call[:2] == ["canvas", "act"]]
    sets = [call[call.index("--set") + 1] if "--set" in call else None for call in acts]
    assert sets == ["repaint_margin=20", None, "repaint_margin=7"]


def test_a_repaint_margin_is_a_whole_number_from_0_to_50(env, world, capsys):
    attach(env, world.server)
    open_nook(world, SELECTION)
    for value in ("51", "-1", "2.5", "x", ""):
        code, events = run(capsys, "fill", "--prompt", "a fern", "--input", f"repaint_margin={value}")
        assert code == 1 and events[-1]["reason"] == (
            f'Repaint_margin must be a whole number from 0 to 50, not "{value}".'
        )
    assert calls_of(env) == []


def test_a_missing_required_prompt_is_refused(env, world, capsys):
    attach(env, world.server)
    open_nook(world, SELECTION)
    code, events = run(capsys, "create")
    assert code == 1 and "--prompt" in events[-1]["reason"] and calls_of(env) == []


def test_a_run_for_a_door_is_refused_once_another_document_is_active(env, world, capsys):
    attach(env, world.server)
    open_nook(world, SELECTION)
    code, events = run(capsys, "remove", "--document", "0:photo.jpg")
    assert code == 1 and events[-1]["reason"] == "The active document is now nook.jpg, not photo.jpg."
    assert events[-1]["code"] == "document_changed"  # what Fugue's panel matches on
    assert calls_of(env) == []
    assert run(capsys, "remove", "--document", "0:nook.jpg")[0] == 0


# --- Fill without words and its strength


def test_fill_with_no_prompt_is_accepted_and_sends_none_so_fugue_fills_from_the_surroundings(env, world, capsys):
    attach(env, world.server)
    open_nook(world, SELECTION)
    for argv in (("fill",), ("fill", "--prompt", "   ")):
        code, events = run(capsys, *argv)
        assert code == 0 and events[-1]["event"] == "done"
    acts = [call for call in calls_of(env) if call[:2] == ["canvas", "act"]]
    assert len(acts) == 2 and all("--prompt" not in call for call in acts)
    assert ACTIONS["fill"].problems(Params(), True) is None


def test_fill_still_sends_a_prompt_that_is_given(env, world, capsys):
    attach(env, world.server)
    open_nook(world, SELECTION)
    assert run(capsys, "fill", "--prompt", "a fern")[0] == 0
    assert acted(env)[acted(env).index("--prompt") + 1] == "a fern"


def test_strength_reaches_fugue_as_a_number_from_0_1_to_1_and_the_default_is_not_sent(env, world, capsys):
    attach(env, world.server)
    open_nook(world, SELECTION)
    for value in ("50", "100", "10", "75"):
        assert run(capsys, "fill", "--prompt", "a fern", "--input", f"strength={value}")[0] == 0
    acts = [call for call in calls_of(env) if call[:2] == ["canvas", "act"]]
    sets = [call[call.index("--set") + 1] if "--set" in call else None for call in acts]
    assert sets == ["strength=0.5", None, "strength=0.1", "strength=0.75"]


def test_strength_and_the_margin_go_together_and_a_strength_is_a_whole_number_from_10_to_100(env, world, capsys):
    attach(env, world.server)
    open_nook(world, SELECTION)
    assert run(capsys, "fill", "--input", "strength=60", "--input", "repaint_margin=20")[0] == 0
    args = acted(env)
    assert [args[i + 1] for i, word in enumerate(args) if word == "--set"] == ["strength=0.6", "repaint_margin=20"]
    before = len(calls_of(env))
    for value in ("9", "101", "0.5", "x", ""):
        code, events = run(capsys, "fill", "--input", f"strength={value}")
        assert code == 1 and events[-1]["reason"] == f'Strength must be a whole number from 10 to 100, not "{value}".'
    assert len(calls_of(env)) == before


def test_an_unknown_action_or_a_malformed_input_is_a_usage_error_with_nothing_on_stdout(capsys):
    for argv in (["run", "paint", "--json"], ["run", "expand", "--input", "side", "--json"]):
        try:
            main(argv)
        except SystemExit as stop:
            assert stop.code == 2
        assert capsys.readouterr().out == ""


def test_a_missing_pack_reaches_the_failed_line_in_fugues_words(env, world, capsys):
    attach(env, world.server)
    open_nook(world)
    (env["fg_home"] / "act_error").write_text(
        json.dumps(
            [
                "pack_missing",
                "Remove background needs the Remove Background pack, which is not installed here. Install it first.",
                "`fugue pack add /x/y` installs it.",
            ]
        )
    )
    code, events = run(capsys, "cutout")
    assert code == 1 and events[-1]["event"] == "failed"
    assert events[-1]["reason"] == (
        "Remove background needs the Remove Background pack, which is not installed here. Install it first."
        " (`fugue pack add /x/y` installs it.)"
    )
    assert world.server.docs[0]["history"] == ["Open"] and list(world.exchange.iterdir()) == []


def test_run_fill_and_fill_are_the_same_job(env, world, capsys):
    attach(env, world.server)
    open_nook(world, SELECTION)
    world.server.psd_size = (456, 586)
    code, run_events = run(capsys, "fill", "--prompt", "a fern", "--seed", "3")
    assert code == 0
    world.server.docs[0]["history"] = ["Open"]
    assert main(["fill", "--prompt", "a fern", "--seed", "3", "--json"]) == 0
    fill_events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [e["event"] for e in run_events] == [e["event"] for e in fill_events]
    assert run_events[-1]["layer"] == fill_events[-1]["layer"] == "Fill 1"


def test_without_json_each_result_says_what_happened(env, world, capsys):
    attach(env, world.server)
    open_nook(world)
    world.server.psd_size = (1280, 1024)
    assert main(["run", "expand"]) == 0
    assert "the picture grew and one new layer holds the new area. Undo once" in capsys.readouterr().out
    world.server.psd_size = (1280, 1024)
    world.server.psd_layers = [("Cutout", True)]
    assert main(["run", "cutout"]) == 0
    assert "the subject is on a new layer and the picture under it is hidden. Undo once" in capsys.readouterr().out
    world.server.psd_size = (2048, 2048)
    assert main(["run", "upscale"]) == 0
    assert 'Done: "nook.jpg (upscaled 2x)" is open as a new document' in capsys.readouterr().out


def test_one_step_is_told_from_two_even_when_the_history_is_full():
    def state(*history):
        return DocState(0, "a", None, tuple(history), 1, 1, None)

    full = [f"step {n}" for n in range(50)]
    start = state(*full)
    assert state(*full[1:], "Canvas Size").one_step_after(start)
    assert not state(*full[2:], "Canvas Size", "Copy layer").one_step_after(start)
    assert state("Open", "Canvas Size").one_step_after(state("Open"))
    assert not state("Open", "Canvas Size", "Copy layer").one_step_after(state("Open"))


# --- select: what Fugue finds becomes PhotoCraft's own selection, not a layer


def selected(args):
    """The mask file Fugue was told to write (`--selection-out`)."""
    return args[args.index("--selection-out") + 1]


def test_select_by_words_makes_the_picture_the_area_and_the_result_the_selection(env, world, capsys):
    attach(env, world.server)
    open_nook(world)
    world.server.psd_size = (1024, 1024)  # Fugue's mask is the picture's size
    code, events = run(capsys, "select", "--prompt", "the left flower pot", "--seed", "4")
    assert code == 0 and [e["event"] for e in events] == ["state"] * 3 + ["done"]
    assert events[-1]["selection"] is True and events[-1]["layer"] is None and events[-1]["document"] is None
    args = acted(env)
    assert args[3] == "select-words" and args[args.index("--prompt") + 1] == "the left flower pot"
    assert "--selection" not in args and "--seed" not in args and selected(args).endswith("-result.png")
    assert [c[:2] for c in calls_of(env) if c[1] in ("import", "new")] == [["canvas", "import"]]  # the whole picture
    assert world.server.called("engine.execute:image.crop") == []
    assert world.server.called("engine.execute:layer.copyToDocument") == []
    assert world.server.loaded_from == [(1, "composite")]
    nook = world.server.docs[0]
    assert nook["history"] == ["Open", "Load Selection"] and nook["selection"] == [0, 0, 1024, 1024]
    assert world.server.names() == ["nook.jpg"] and world.server.active == 0  # no scratch document is left
    assert list(world.exchange.iterdir()) == []
    assert not [c for c in calls_of(env) if c[1] == "export"]  # the selection is not a picture exported from the canvas
    canvas_calls = [c[1] for c in calls_of(env) if c[0] == "canvas"]
    assert canvas_calls == ["import", "act", "rm"]  # no layer name: nothing is read from the canvas


def test_a_selection_is_the_area_to_look_in_and_the_whole_picture_still_goes_over(env, world, capsys):
    attach(env, world.server)
    open_nook(world, SELECTION)
    world.server.psd_size = (1024, 1024)
    code, events = run(capsys, "select", "--prompt", "the flower pot")
    assert code == 0 and events[-1]["selection"] is True
    assert "--selection" in acted(env)
    assert (
        len(world.server.called("engine.execute:select.saveSelection")) == 1
    )  # the area, as a mask the picture's size
    assert world.server.called("engine.execute:image.crop") == []  # not cut to the area: Fugue looks in it itself
    assert world.server.docs[0]["history"] == ["Open", "Load Selection"]  # one step replaces the area
    assert world.server.docs[0]["selection"] == [0, 0, 1024, 1024]


def test_select_subject_ignores_the_selection_and_takes_no_prompt(env, world, capsys):
    attach(env, world.server)
    open_nook(world, SELECTION)
    world.server.psd_size = (1024, 1024)
    code, events = run(capsys, "select-subject", "--prompt", "ignored")
    assert code == 0 and events[-1]["selection"] is True
    args = acted(env)
    assert args[3] == "select-subject" and "--prompt" not in args and "--selection" not in args
    assert world.server.called("engine.execute:select.saveSelection") == []
    assert selected(args).endswith("-result.png")
    assert world.server.docs[0]["history"] == ["Open", "Load Selection"]


def test_select_needs_words(env, world, capsys):
    attach(env, world.server)
    open_nook(world)
    code, events = run(capsys, "select")
    assert code == 1 and "needs a prompt" in events[-1]["reason"] and calls_of(env) == []


def test_nothing_matched_says_so_in_fugues_words_and_keeps_the_selection(env, world, capsys):
    attach(env, world.server)
    open_nook(world, SELECTION)
    (env["fg_home"] / "mode").write_text("nothing_matched")
    code, events = run(capsys, "select", "--prompt", "a giraffe")
    assert code == 1 and events[-1]["event"] == "failed"
    assert events[-1]["reason"] == "Nothing matched “a giraffe”. Try fewer words. Your selection is as it was."
    nook = world.server.docs[0]
    assert nook["history"] == ["Open"] and nook["selection"] == SELECTION
    assert world.server.called("engine.execute:select.loadSelection") == []
    assert world.server.names() == ["nook.jpg"] and list(world.exchange.iterdir()) == []


def test_a_mask_of_another_size_is_refused_and_nothing_is_selected(env, world, capsys):
    attach(env, world.server)
    open_nook(world, SELECTION)
    world.server.psd_size = (700, 500)
    code, events = run(capsys, "select", "--prompt", "the pot")
    assert code == 1 and "Fugue's selection is 700 x 500 px but the picture is 1024 x 1024 px" in events[-1]["reason"]
    assert world.server.docs[0]["history"] == ["Open"] and world.server.docs[0]["selection"] == SELECTION
    assert world.server.names() == ["nook.jpg"]


def test_a_fugue_that_wrote_no_selection_file_is_said_so(env, world, capsys, monkeypatch):
    attach(env, world.server)
    open_nook(world)
    monkeypatch.setattr(fake_fugue, "_act", lambda *a, **k: fake_fugue._reply({"canvas": "canvas-1", "status": "ok"}))
    code, events = run(capsys, "select", "--prompt", "the pot")
    assert code == 1 and "cannot hand a selection back" in events[-1]["reason"]
    assert world.server.docs[0]["history"] == ["Open"]


def test_a_fugue_from_before_selection_out_is_said_so(env, world, capsys):
    attach(env, world.server)
    open_nook(world)
    (env["fg_home"] / "act_error").write_text(
        json.dumps(["usage", "Unknown option “--selection-out” for `fugue canvas act`.", ""])
    )
    code, events = run(capsys, "select", "--prompt", "the pot")
    assert code == 1
    assert events[-1]["reason"] == (
        "This Fugue cannot hand a selection back (`canvas act --selection-out` needs a newer one)."
        " Your selection is as it was."
    )


def test_select_in_words_for_a_person(env, world, capsys):
    attach(env, world.server)
    open_nook(world)
    world.server.psd_size = (1024, 1024)
    assert main(["run", "select", "--prompt", "the pot"]) == 0
    assert capsys.readouterr().out.startswith("Done: the selection is now what Fugue found. Undo once")


def test_a_single_runs_how_many_finished_is_not_part_of_the_reason(env, world, capsys):
    attach(env, world.server)
    open_nook(world)
    (env["fg_home"] / "act_error").write_text(
        json.dumps(["setup_missing", "The pack has no Python environment. (0 of 1 run(s) finished.)", "Run uv sync."])
    )
    code, events = run(capsys, "select", "--prompt", "the pot")
    assert code == 1
    assert events[-1]["reason"] == "The pack has no Python environment. (Run uv sync.) Your selection is as it was."


def test_a_chosen_model_reaches_fugue_as_its_input_and_the_default_is_not_sent(env, world, capsys):
    attach(env, world.server)
    open_nook(world, SELECTION)
    for argv in (
        ("fill", "--prompt", "a fern", "--input", "model=flux-2-klein-4b-Q8_0.gguf"),
        ("fill", "--prompt", "a fern", "--input", "model="),
        ("fill", "--prompt", "a fern", "--input", "repaint_margin=9", "--input", "model=sub/odd name.gguf"),
    ):
        assert run(capsys, *argv)[0] == 0
    acts = [call for call in calls_of(env) if call[:2] == ["canvas", "act"]]
    sets = [[call[i + 1] for i, word in enumerate(call) if word == "--set"] for call in acts]
    assert sets == [["model=flux-2-klein-4b-Q8_0.gguf"], [], ["repaint_margin=9", "model=sub/odd name.gguf"]]


def test_a_model_is_named_by_a_file_and_whether_fugue_has_it_is_for_fugue_to_say(env, world, capsys):
    attach(env, world.server)
    open_nook(world, SELECTION)
    code, events = run(capsys, "fill", "--prompt", "a fern", "--input", "model=" + "x" * 300)
    assert code == 1 and events[-1]["reason"].startswith("Model must be the name of a model file")
    code, events = run(capsys, "fill", "--prompt", "a fern", "--input", "model=bad\nname")
    assert code == 1 and events[-1]["reason"].startswith("Model must be the name of a model file")
    assert calls_of(env) == []


def test_the_actions_that_run_a_diffusion_model_offer_one():
    with_model = sorted(name for name, action in ACTIONS.items() if any(item.model for item in action.inputs))
    assert with_model == ["create", "expand", "fill", "remove"]


def test_where_it_runs_is_passed_to_fugue_as_given_and_nothing_else():
    fill = ACTIONS["fill"]
    plain = fill.fugue_args(Params(prompt="a fern"))
    assert plain == ["--prompt", "a fern"]  # no place chosen: Fugue's own placement, nothing sent
    placed = Placement(
        on="gx10",
        provider="fal.ai",
        allow_remote=("fal.ai",),
        over_budget=("fal.ai", "RunPod"),
        fetch_missing=True,
        use_host_files=True,
    )
    assert fill.fugue_args(Params(prompt="a fern", placement=placed)) == [
        "--prompt", "a fern", "--on", "gx10", "--provider", "fal.ai", "--allow-remote", "fal.ai",
        "--over-budget", "fal.ai", "--over-budget", "RunPod", "--fetch-missing", "--use-host-files",
    ]  # fmt: skip
    assert Placement().fugue_args() == [] and Placement(on="local").fugue_args() == ["--on", "local"]
    for name in ACTIONS:  # every action takes a place, whatever else it takes
        assert ACTIONS[name].fugue_args(Params(placement=Placement(on="gx10")))[-2:] == ["--on", "gx10"]


# --- run workflow: one of the person's own Fugue workflows, its Action built from the flags


def own(capsys, result, selection, *more):
    return run(
        capsys, "workflow", "--fugue-action", "my-flow", "--result", result, "--selection", selection, "--title", *more
    )


def test_the_workflow_marker_is_a_row_an_older_fugue_parses_and_hides():
    marker = ACTIONS["workflow"].as_json()
    # What Fugue's parseActions (photocraft_json.cpp) asks of every row, with words it knows.
    assert isinstance(marker["name"], str) and marker["name"] and isinstance(marker["fugue_action"], str)
    assert marker["fugue_action"] and isinstance(marker["seed"], bool) and marker["inputs"] == []
    assert marker["selection"] in ("required", "optional", "none") and marker["prompt"] in (
        "required",
        "optional",
        "none",
    )
    assert marker["result"] in ("layer", "grow", "document", "selection")


def test_a_workflow_with_a_layer_result_runs_its_action_with_its_inputs(env, world, capsys):
    attach(env, world.server)
    open_nook(world, SELECTION)
    world.server.psd_size = (456, 586)
    code, events = own(
        capsys,
        "layer",
        "required",
        "My fill",
        "--prompt",
        "a fern",
        "--seed",
        "3",
        "--set",
        "steps=20",
        "--set",
        "reference=/tmp/a=b.png",
    )
    assert code == 0 and events[-1]["layer"] == "Fill 1", events
    args = acted(env)
    assert args[2:4] == ["canvas-1", "my-flow"]
    assert args[args.index("--prompt") + 1] == "a fern" and args[args.index("--seed") + 1] == "3"
    sets = [args[i + 1] for i, arg in enumerate(args) if arg == "--set"]
    assert sets == ["steps=20", "reference=/tmp/a=b.png"]  # as given, in order
    assert args[args.index("--selection") + 1].endswith("-mask.png") and "--selection-out" not in args
    assert len(world.server.called("engine.execute:image.crop")) == 1  # the selection and its context, as Fill's
    assert world.server.docs[0]["history"] == ["Open", "Copy layer"]


def test_workflow_variations_land_in_a_group_named_by_its_title(env, world, capsys):
    attach(env, world.server)
    open_nook(world, SELECTION)
    world.server.psd_size = (456, 586)
    world.server.psd_layers = [(f"Fill 1 ({n} of 3)", True, n == 1) for n in (3, 2, 1)] + [("Picture", False)]
    code, events = own(capsys, "layer", "required", "My fill", "--count", "3")
    assert code == 0 and events[-1]["layer"] == "My fill" and len(events[-1]["variations"]) == 3
    assert acted(env)[acted(env).index("--count") + 1] == "3"


def test_a_workflow_with_a_document_result_opens_one_named_by_its_title(env, world, capsys):
    attach(env, world.server)
    open_nook(world, SELECTION)
    code, events = own(capsys, "document", "optional", " My {big} picture ")
    assert code == 0 and events[-1]["document"] == "My {big} picture" and events[-1]["layer"] is None
    args = acted(env)
    assert args[3] == "my-flow" and "--selection" not in args and "--selection-out" not in args
    assert world.server.docs[0]["history"] == ["Open"]  # the original is untouched


def test_a_workflow_with_a_selection_result_hands_the_whole_picture_and_loads_the_mask(env, world, capsys):
    attach(env, world.server)
    open_nook(world, SELECTION)
    world.server.psd_size = (1024, 1024)
    code, events = own(capsys, "selection", "optional", "My select")
    assert code == 0 and events[-1]["selection"] is True
    args = acted(env)
    assert args[3] == "my-flow" and selected(args).endswith("-result.png") and "--selection" in args
    assert world.server.called("engine.execute:image.crop") == []
    assert world.server.docs[0]["history"] == ["Open", "Load Selection"]


def test_a_workflow_that_makes_a_selection_makes_one(env, world, capsys):
    attach(env, world.server)
    open_nook(world, SELECTION)
    code, events = own(capsys, "selection", "optional", "My select", "--count", "2")
    assert code == 1 and "makes one result" in events[-1]["reason"] and calls_of(env) == []


@pytest.mark.parametrize(
    ("argv", "said"),
    [
        (["--result", "grow", "--selection", "none"], "argument --result: invalid choice: 'grow'"),
        (["--result", "layer", "--selection", "some"], "argument --selection: invalid choice: 'some'"),
        (["--result", "layer", "--selection", "none", "--title", " "], "`run workflow` needs --title."),
        (["--result", "layer"], "`run workflow` needs --selection."),
        (["--set", "novalue"], "'novalue' is not NAME=VALUE"),
    ],
)
def test_a_workflow_run_with_bad_flags_is_refused_in_words(env, capsys, argv, said):
    with pytest.raises(SystemExit) as exited:
        main(["run", "workflow", "--fugue-action", "my-flow", "--title", "x", *argv, "--json"])
    assert exited.value.code == 2 and said in capsys.readouterr().err


def test_the_workflow_flags_are_refused_on_a_fixed_action(capsys):
    with pytest.raises(SystemExit) as exited:
        main(["run", "fill", "--set", "steps=4"])
    assert exited.value.code == 2 and "for `run workflow` only" in capsys.readouterr().err
