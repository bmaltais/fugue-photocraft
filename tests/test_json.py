"""The machine-readable interface: `status --json`, `launch --json` and `fill --json`."""

import json
import os
import signal
import threading
import time
from pathlib import Path

import fake_fugue
import pytest
from conftest import attach

from fugue_photocraft import session
from fugue_photocraft.actions import ACTIONS, Params
from fugue_photocraft.cli import main, report_json
from fugue_photocraft.job import Job, State
from fugue_photocraft.pipeline import run_job
from fugue_photocraft.previews import Previews

STATUS_KEYS = ["connected", "version", "document", "selection", "reason", "code", "binary"]


def status(capsys):
    """Run `status --json`: its exit code, how long it took, and its one JSON object."""
    began = time.monotonic()
    code = main(["status", "--json"])
    took = time.monotonic() - began
    out = capsys.readouterr().out
    assert out.count("\n") == 1  # one line, one object
    report = json.loads(out)
    assert list(report) == STATUS_KEYS
    return code, took, report


def test_status_of_a_connected_photocraft_with_a_document_and_a_selection(env, world, capsys):
    attach(env, world.server)
    world.server.add_document("nook.jpg", 1024, 768, [520, 240, 200, 330])
    before = len(world.server.calls)
    code, took, report = status(capsys)
    assert code == 0
    assert report == {
        "connected": True,
        "version": "0.23.1",
        "document": {"name": "nook.jpg", "width": 1024, "height": 768},
        "selection": {"x": 520, "y": 240, "width": 200, "height": 330},
        "reason": None,
        "code": None,
        "binary": {"path": env["PHOTOCRAFT_BIN"], "source": "PHOTOCRAFT_BIN"},
    }
    assert took < 0.3  # the panel asks about once a second
    # The version check, then the one document call; nothing else.
    assert [m for m, _ in world.server.calls[before:]] == ["ui.inspect", "engine.execute:document.inspect"]


def test_status_with_no_selection_says_to_select(env, world, capsys):
    attach(env, world.server)
    world.server.add_document("nook.jpg", 1024, 768)
    code, _, report = status(capsys)
    assert code == 0 and report["connected"] is True and report["selection"] is None
    assert report["document"] == {"name": "nook.jpg", "width": 1024, "height": 768}
    assert "no selection" in report["reason"].lower() and report["code"] == "no_selection"


def test_status_with_no_document_says_so(env, world, capsys):
    attach(env, world.server)
    code, _, report = status(capsys)
    assert code == 0 and report["connected"] is True and report["version"] == "0.23.1"
    assert report["document"] is None and report["selection"] is None
    assert report["reason"] == "No document is open in PhotoCraft." and report["code"] == "no_document"


def test_status_when_photocraft_refuses_the_document_call_for_another_reason(env, world, capsys):
    attach(env, world.server)
    original = world.server._command

    def busy(command, params):
        if command == "document.inspect":
            raise ValueError("command `document.inspect` is not available right now: a dialog is open")
        return original(command, params)

    world.server._command = busy
    code, _, report = status(capsys)
    assert code == 0 and report["connected"] is True and report["document"] is None
    assert "a dialog is open" in report["reason"] and report["code"] == "refused"


def test_status_when_photocraft_was_not_launched_by_us(env, capsys):
    code, _, report = status(capsys)
    assert code == 0 and report["connected"] is False and report["version"] is None
    assert "was not started by `fugue-photocraft launch`" in report["reason"] and report["code"] == "not_launched"


def test_status_when_photocraft_has_gone(env, capsys):
    token = session.runtime_dir(env) / "token"
    session.ensure_token(token)
    session.session_file(env).write_text(
        json.dumps({"port": session.free_port(), "token_file": str(token), "exchange": str(session.exchange_dir(env))})
    )
    code, _, report = status(capsys)
    assert code == 0 and report["connected"] is False and report["document"] is None
    assert "does not answer" in report["reason"] and "launch" in report["reason"]
    assert report["code"] == "not_answering"


def test_status_of_an_unsupported_version_names_it(env, world, capsys):
    attach(env, world.server)
    world.server.version = "0.25.0"
    world.server.add_document("nook.jpg", 100, 100, [1, 1, 5, 5])
    code, _, report = status(capsys)
    assert code == 0 and report["connected"] is False
    assert report["version"] == "0.25.0" and report["document"] is None and report["selection"] is None
    assert "0.25.0 is not supported" in report["reason"] and report["code"] == "unsupported_version"


def test_status_when_photocraft_does_not_answer_in_time(env, world, capsys, monkeypatch):
    attach(env, world.server)
    monkeypatch.setattr("fugue_photocraft.status.ANSWER_WITHIN", 0.2)
    release = threading.Event()
    original = world.server._dispatch

    def stuck(message):
        if message["method"] == "engine.execute":
            release.wait(5)
        return original(message)

    world.server._dispatch = stuck
    try:
        code, took, report = status(capsys)
    finally:
        release.set()
    assert code == 0 and report["connected"] is False and report["version"] is None
    assert took < 2 and report["reason"] and report["code"] == "not_answering"


def test_status_when_photocraft_answers_in_a_way_it_cannot_read_is_refused(env, world, capsys):
    attach(env, world.server)
    original = world.server._command

    def odd(command, params):
        return {"name": "x"} if command == "document.inspect" else original(command, params)

    world.server._command = odd
    code, _, report = status(capsys)
    assert code == 0 and report["connected"] is False and report["code"] == "refused"
    assert "does not understand" in report["reason"]


def test_status_without_json_is_a_sentence(env, world, capsys):
    attach(env, world.server)
    world.server.add_document("nook.jpg", 1024, 768, [5, 6, 200, 330])
    assert main(["status"]) == 0
    assert (
        capsys.readouterr().out
        == "Connected to PhotoCraft 0.23.1. nook.jpg (1024x768): a selection of 200x330 at 5,6.\n"
    )


def test_launch_json_prints_the_pid_and_the_port(env, capsys):
    assert main(["launch", "--json"]) == 0
    out = capsys.readouterr().out
    started = session.find(env)
    try:
        binary = {"path": env["PHOTOCRAFT_BIN"], "source": "PHOTOCRAFT_BIN"}
        assert json.loads(out) == {"pid": started.pid, "port": started.port, "binary": binary}
        assert out.count("\n") == 1
    finally:
        os.kill(started.pid, signal.SIGKILL)


def test_launch_json_failure_is_an_error_object_and_a_non_zero_exit(env, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_PC_EXIT", "0")
    assert main(["launch", "--json"]) == 1
    out = capsys.readouterr().out
    assert out.count("\n") == 1 and "exited (code 0)" in json.loads(out)["error"]


def fill(capsys, *extra):
    """Run `fill --json`: the exit code, and stdout as parsed lines (every line must be JSON; nothing else is there)."""
    code = main(["fill", "--prompt", "a fern", "--seed", "3", "--json", *extra])
    out = capsys.readouterr().out
    assert out == "" or out.endswith("\n")
    return code, [json.loads(line) for line in out.splitlines()]


def states(*names):
    return [{"event": "state", "state": name} for name in names]


def test_a_fill_says_each_state_and_ends_with_done(env, world, capsys):
    attach(env, world.server)
    world.server.add_document("nook.jpg", 1024, 1024, [520, 240, 200, 330])
    world.server.psd_size = (456, 586)
    code, events = fill(capsys)
    assert code == 0
    assert events[:-1] == states("handing_out", "generating", "handing_back")
    done = events[-1]
    assert done["event"] == "done" and done["layer"] == "Fill 1"
    assert set(done["seconds"]) == {"out", "fugue", "back"} and all(
        isinstance(v, float) for v in done["seconds"].values()
    )
    assert world.server.docs[0]["history"] == ["Open", "Copy layer"]


def test_a_failed_fill_ends_with_failed_and_the_reason(env, world, capsys):
    attach(env, world.server)
    world.server.add_document("nook.jpg", 1024, 1024, [520, 240, 200, 330])
    (env["fg_home"] / "mode").write_text("model_missing")
    code, events = fill(capsys)
    assert code == 1
    assert events[:-1] == states("handing_out", "generating", "failed")[:2] or events[:2] == states(
        "handing_out", "generating"
    )
    assert events[-1] == {
        "event": "failed",
        "reason": "The model flux-2-klein is not on this machine. (Run fugue model get generative-fill)",
        "saved_to": None,
        "code": "model_missing",
    }
    assert [e["event"] for e in events].count("failed") == 1


def test_a_refusal_before_any_work_is_a_failed_line_too(env, world, capsys):
    attach(env, world.server)
    world.server.add_document("nook.jpg", 1024, 1024)
    code, events = fill(capsys)
    assert code == 1 and events[0] == states("handing_out")[0]
    assert events[-1]["event"] == "failed" and "no selection" in events[-1]["reason"].lower()


def test_a_fill_that_cannot_start_is_one_failed_line(env, capsys):
    code, events = fill(capsys)
    assert code == 1 and len(events) == 1
    assert (
        events[0]["event"] == "failed" and "was not started by" in events[0]["reason"] and events[0]["saved_to"] is None
    )


def test_a_fill_without_fugue_is_one_failed_line(env, world, capsys, monkeypatch):
    attach(env, world.server)
    monkeypatch.delenv("FUGUE_BIN")
    monkeypatch.setenv("PATH", "/nonexistent")
    code, events = fill(capsys)
    assert code == 1 and len(events) == 1 and "no `fugue` on PATH" in events[0]["reason"]


def test_the_failed_line_carries_where_a_kept_result_is():
    lines = []
    job = Job(id="a", action="fill", state=State.FAILED, reason="edited meanwhile", saved_to="/x/result.psd")
    assert report_json(job, lines.append) == 1
    assert lines == [{"event": "failed", "reason": "edited meanwhile", "saved_to": "/x/result.psd", "code": None}]


@pytest.mark.real_fugue
def test_ctrl_c_ends_with_cancelled_and_exit_130(env, world, capsys):
    attach(env, world.server)
    world.server.add_document("nook.jpg", 1024, 1024, [520, 240, 200, 330])
    (env["fg_home"] / "mode").write_text("slow")

    def interrupt():
        for _ in range(200):
            if (env["fg_home"] / "started").exists():
                break
            time.sleep(0.05)
        os.kill(os.getpid(), signal.SIGINT)

    threading.Thread(target=interrupt).start()
    code, events = fill(capsys)
    assert code == 130
    assert events == [*states("handing_out", "generating"), {"event": "cancelled"}]
    assert world.server.docs[0]["history"] == ["Open"]


@pytest.mark.real_fugue
def test_sampling_previews_are_reported_with_a_copy_of_each_frame(env, world, capsys):
    attach(env, world.server)
    world.server.add_document("nook.jpg", 1024, 1024, [520, 240, 200, 330])
    (env["fg_home"] / "mode").write_text("previews")
    code, events = fill(capsys)
    assert code == 0
    assert [e["event"] for e in events] == ["state", "state", *["progress"] * 4, "state", "done"]
    progress = events[2:6]
    assert [(e["step"], e["of"]) for e in progress] == [(1, 4), (2, 4), (3, 4), (4, 4)]
    exchange = session.exchange_dir(env)
    paths = [Path(e["preview"]) for e in progress]
    assert len(set(paths)) == 4 and all(p.is_absolute() and p.parent == exchange for p in paths)
    assert list(exchange.iterdir()) == []  # the copies go with the job


def test_each_preview_is_a_copy_that_a_later_frame_does_not_change(world):
    (world.fugue_home / "mode").write_text("previews")
    (world.fugue_home / "frames").write_text("3")
    world.server.add_document("nook.jpg", 1024, 1024, [520, 240, 200, 330])
    seen: list[tuple[dict, bytes]] = []

    def report(event):
        if event["event"] == "progress":
            seen.append((event, Path(event["preview"]).read_bytes()))
            for earlier, content in seen:  # every copy made so far is as it was when it was reported
                assert Path(earlier["preview"]).read_bytes() == content

    world.setup.previews = Previews(world.setup.fugue, world.exchange, report)
    job = run_job(ACTIONS["fill"], Params(prompt="a fern"), world.setup)
    assert job.state is State.DONE, job.reason
    assert [content for _, content in seen] == [b"frame 1", b"frame 2", b"frame 3"]
    assert list(world.exchange.iterdir()) == []


def test_a_preview_without_events_is_still_a_progress_line_with_nulls(world):
    (world.fugue_home / "mode").write_text("previews")
    (world.fugue_home / "frames").write_text("1")
    (world.fugue_home / "quiet").write_text("yes")
    world.server.add_document("nook.jpg", 1024, 1024, [520, 240, 200, 330])
    lines: list[dict] = []
    world.setup.previews = Previews(world.setup.fugue, world.exchange, lines.append)
    assert run_job(ACTIONS["fill"], Params(prompt="a fern"), world.setup).state is State.DONE
    assert lines == [{"event": "progress", "step": 1, "of": None, "preview": None}]


def test_without_json_nothing_is_asked_of_fugue_but_the_fill(env, world, capsys):
    attach(env, world.server)
    world.server.add_document("nook.jpg", 1024, 1024, [520, 240, 200, 330])
    (env["fg_home"] / "mode").write_text("previews")
    (env["fg_home"] / "frames").write_text("1")
    assert main(["fill", "--prompt", "a fern"]) == 0
    out = capsys.readouterr().out
    assert "one new layer with a mask" in out and out.count("\n") == 1
    assert [c[:2] for c in fake_fugue.calls(env["fg_home"])] == [
        ["canvas", "import"],
        ["canvas", "layer"],
        ["canvas", "act"],
        ["canvas", "export"],
        ["canvas", "rm"],
    ]


def test_where_it_runs_goes_to_fugue_as_given_and_nothing_is_sent_without_it(env, world, capsys):
    attach(env, world.server)
    world.server.add_document("nook.jpg", 1024, 1024, [520, 240, 200, 330])
    assert fill(capsys)[0] == 0
    world.server.add_document("nook.jpg", 1024, 1024, [520, 240, 200, 330])
    code, _ = fill(capsys, "--on", "gx10", "--over-budget", "RunPod", "--fetch-missing", "--use-host-files")
    assert code == 0
    acts = [call for call in fake_fugue.calls(env["fg_home"]) if call[:2] == ["canvas", "act"]]
    assert "--on" not in acts[0] and "--fetch-missing" not in acts[0] and "--over-budget" not in acts[0]
    assert "--use-host-files" not in acts[0]
    at = acts[1].index("--on")
    assert acts[1][at : at + 6] == ["--on", "gx10", "--over-budget", "RunPod", "--fetch-missing", "--use-host-files"]


def test_a_host_that_does_not_answer_is_fugues_words_and_its_code(env, world, capsys):
    attach(env, world.server)
    world.server.add_document("nook.jpg", 1024, 1024, [520, 240, 200, 330])
    (env["fg_home"] / "act_error").write_text(
        json.dumps(["provider_unreachable", "gx10 is not answering, and this workflow runs on it."])
    )
    code, events = fill(capsys, "--on", "gx10")
    assert code == 1
    assert events[-1]["event"] == "failed" and events[-1]["code"] == "provider_unreachable"
    assert events[-1]["reason"].startswith("gx10 is not answering, and this workflow runs on it.")
    assert world.server.names() == ["nook.jpg"]  # nothing pasted, nothing opened
