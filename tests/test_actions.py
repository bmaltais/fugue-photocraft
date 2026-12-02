"""The actions beyond fill: the list a program reads, each kind of result, and the refusals."""

import json

import fake_fugue
from conftest import attach

from fugue_photocraft.actions import ACTIONS, Params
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

CONTRACT = [
    row(
        name="fill",
        fugue_action="generative-fill",
        selection="required",
        prompt="required",
        count={"max": 4},
        inputs=[MARGIN],
    ),
    row(name="remove", fugue_action="remove", selection="required", prompt="none", inputs=[MARGIN]),
    row(
        name="expand",
        fugue_action="expand",
        selection="none",
        prompt="optional",
        result="grow",
        inputs=[
            {"name": "side", "choices": ["left", "right", "top", "bottom"], "default": "right"},
            {"name": "amount", "choices": ["25%", "50%"], "default": "25%"},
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
    assert "expand: grow; selection none, prompt optional, side (left/right/top/bottom, default right)" in out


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


def test_an_edit_while_fugue_works_means_nothing_grows(world):
    open_nook(world)
    world.server.psd_size = (1280, 1024)
    original = world.setup.fugue.run

    def edit_then_run(args, on_line=None):
        if args[:2] == ["canvas", "export"]:
            world.server.edit(0, "Brush")
        return original(args, on_line=on_line)

    world.setup.fugue.run = edit_then_run
    job = run_job(ACTIONS["expand"], Params(), world.setup)
    assert job.state is State.FAILED and "edited while Fugue worked" in job.reason and job.saved_to
    assert world.server.docs[0]["width"] == 1024 and world.server.docs[0]["history"] == ["Open", "Brush"]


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
    assert code == 1 and events[-1]["reason"] == 'Expand has no input "width". Its inputs are side, amount.'
    world.server.docs[0]["selection"] = SELECTION
    code, events = run(capsys, "remove", "--input", "x=1")
    assert code == 1 and events[-1]["reason"] == 'Remove has no input "x". Its inputs are repaint_margin.'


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
    code, events = run(capsys, "fill")
    assert code == 1 and "--prompt" in events[-1]["reason"] and calls_of(env) == []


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
    world.server.psd_size = (2048, 2048)
    assert main(["run", "upscale"]) == 0
    assert 'Done: "nook.jpg (upscaled 2x)" is open as a new document' in capsys.readouterr().out


def test_one_step_is_told_from_two_even_when_the_history_is_full():
    def state(*history):
        return DocState(0, "a", None, 1, tuple(history), 1, 1, None)

    full = [f"step {n}" for n in range(50)]
    start = state(*full)
    assert state(*full[1:], "Canvas Size").one_step_after(start)
    assert not state(*full[2:], "Canvas Size", "Copy layer").one_step_after(start)
    assert state("Open", "Canvas Size").one_step_after(state("Open"))
    assert not state("Open", "Canvas Size", "Copy layer").one_step_after(state("Open"))
