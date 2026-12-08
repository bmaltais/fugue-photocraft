"""Doors from PhotoCraft: Fugue's rows in Filter > Plug-ins, and the pick they leave in the history."""

import base64
import json
import os
import shutil
import subprocess
import sys
import time

import pytest
from fake_photocraft import TOKEN, FakePhotoCraft

from fugue_photocraft import doors
from fugue_photocraft.control import ControlClient

REMOVE = next(door for door in doors.DOORS if door.key == "remove")


@pytest.fixture
def pc(tmp_path):
    server = FakePhotoCraft(tmp_path, version="0.24.3")
    client = ControlClient.connect(server.port, TOKEN, timeout=10)
    yield server, client
    client.close()
    server.close()


def run_wasm(module: bytes) -> dict:
    """Load the module in a real WebAssembly engine (Node's) and call each export as PhotoCraft does."""
    script = """
    const b = Buffer.from(process.argv[1], 'base64');
    if (!WebAssembly.validate(b)) { console.log(JSON.stringify({valid: false})); process.exit(); }
    const e = new WebAssembly.Instance(new WebAssembly.Module(b), {}).exports;
    const m = e.pc_manifest(), len = Number(m >> 32n), at = Number(m & 0xffffffffn);
    const manifest = new TextDecoder().decode(new Uint8Array(e.memory.buffer, at, len));
    const band = e.pc_alloc(16 * 1024 * 1024), params = e.pc_alloc(300);
    new Float32Array(e.memory.buffer, band, 4).set([0.25, 0.5, 0.75, 1]);
    const filtered = e.pc_filter(band, 16, 1, 1, 4, 0, params, 2);
    const pixels = Array.from(new Float32Array(e.memory.buffer, band, 4));
    const imports = WebAssembly.Module.imports(new WebAssembly.Module(b)).length;
    const abi = e.pc_abi_version();
    console.log(JSON.stringify({valid: true, abi, manifest, band, params, filtered, pixels, imports}));
    """
    if not shutil.which("node"):
        pytest.skip("no node to run WebAssembly")
    out = subprocess.run(["node", "-e", script, base64.b64encode(module).decode()], capture_output=True, check=True)
    return json.loads(out.stdout)


def test_each_door_is_a_filter_module_that_changes_no_pixel():
    for door in doors.DOORS:
        got = run_wasm(doors.module(door))
        assert got["valid"] and got["abi"] == 1 and got["imports"] == 0
        assert json.loads(got["manifest"]) == doors.manifest(door)
        assert got["filtered"] == 0 and got["pixels"] == [0.25, 0.5, 0.75, 1]
        assert got["params"] >= got["band"] + 16 * 1024 * 1024  # memory grew for the band; blocks do not overlap


def test_rows_keep_their_order_and_take_no_parameters():
    ids = [doors.plugin_id(door) for door in doors.DOORS]
    assert ids == sorted(ids)  # PhotoCraft sorts the rows by id
    assert doors.DOORS[0].name == "Fugue…" and all(doors.manifest(d)["params"] == {} for d in doors.DOORS)


def test_install_and_remove(pc):
    server, client = pc
    doors.install(client)
    assert sorted(server.plugins) == sorted(doors.plugin_id(door) for door in doors.DOORS)
    doors.remove(client)
    assert server.plugins == {}


def picked_on(server, index):
    """What the watcher sees of a document: its history, and whether there is something to redo."""
    return server.docs[index]["history"], bool(server.docs[index]["redo"])


def test_a_pick_is_found_once_and_its_step_undone(pc):
    server, client = pc
    index = server.add_document("photo.jpg", 100, 100)
    watcher = doors.Watcher(client)
    assert watcher.poll() is None  # the first look
    server.edit(index, "Brush")
    assert watcher.poll() is None
    server.edit(index, REMOVE.name)
    assert watcher.poll() == doors.Pick(REMOVE, "0:photo.jpg")
    assert picked_on(server, index) == (["Open", "Brush"], True)  # one undo; the no-op step is all there is to redo
    assert server.called("engine.execute:history.deleteState") == []
    assert watcher.poll() is None


def test_an_idle_look_is_one_cheap_call(pc):
    server, client = pc
    server.add_document("photo.jpg", 100, 100)
    watcher = doors.Watcher(client)
    watcher.poll()
    server.calls.clear()
    changed = watcher.changed_at
    assert watcher.poll() is None and watcher.poll() is None
    assert [call for call, _ in server.calls] == ["engine.execute:session.inspect"] * 2
    assert watcher.changed_at == changed  # quiet, so the command looks less often
    server.edit(0, "Brush")
    watcher.poll()
    assert watcher.changed_at > changed


def test_a_redo_of_the_undone_door_step_starts_nothing_and_a_new_pick_does(pc):
    server, client = pc
    index = server.add_document("photo.jpg", 100, 100)
    watcher = doors.Watcher(client)
    watcher.poll()
    server.edit(index, REMOVE.name)
    assert watcher.poll() == doors.Pick(REMOVE, "0:photo.jpg")
    server.press("edit.redo")
    assert watcher.poll() is None  # a Redo or the same door again: not sure, so nothing runs and the step stays
    assert picked_on(server, index) == (["Open", REMOVE.name], False)
    assert server.notices == [{"title": f"Pick {REMOVE.name} again to start it", "tone": "neutral"}]
    server.edit(index, REMOVE.name)  # picked again
    assert watcher.poll() == doors.Pick(REMOVE, "0:photo.jpg")
    assert picked_on(server, index) == (["Open", REMOVE.name], True)


def test_a_pick_after_an_undo_asks_for_the_pick_again(pc):
    server, client = pc
    index = server.add_document("photo.jpg", 100, 100)
    server.edit(index, "Brush")
    watcher = doors.Watcher(client)
    watcher.poll()
    server.press("edit.undo")
    assert watcher.poll() is None
    server.edit(index, REMOVE.name)  # what was there to redo might have been a door step: no run
    assert watcher.poll() is None and len(server.notices) == 1
    server.edit(index, REMOVE.name)
    assert watcher.poll() == doors.Pick(REMOVE, "0:photo.jpg")


def test_a_door_step_from_before_the_first_look_is_left_alone(pc):
    server, client = pc
    index = server.add_document("photo.jpg", 100, 100)
    server.edit(index, REMOVE.name)
    watcher = doors.Watcher(client)
    assert watcher.poll() is None and watcher.poll() is None
    assert server.docs[index]["history"] == ["Open", REMOVE.name]
    server.edit(index, REMOVE.name)  # picked again, now that someone listens
    assert watcher.poll() == doors.Pick(REMOVE, "0:photo.jpg")
    assert server.docs[index]["history"] == ["Open", REMOVE.name]
    assert watcher.poll() is None  # the old step on top is not a new pick


def test_undo_back_to_a_left_door_step_starts_nothing_and_loses_nothing(pc):
    server, client = pc
    index = server.add_document("photo.jpg", 100, 100)
    server.edit(index, REMOVE.name)  # picked while nobody listened, or left by a crash
    watcher = doors.Watcher(client)
    watcher.poll()
    server.edit(index, "Brush")
    assert watcher.poll() is None
    server.press("edit.undo")
    assert watcher.poll() is None
    assert picked_on(server, index) == (["Open", REMOVE.name], True)
    server.press("edit.redo")  # the person's Brush is still there to redo
    assert watcher.poll() is None and server.docs[index]["history"] == ["Open", REMOVE.name, "Brush"]
    assert server.called("engine.execute:edit.undo") == []


def once_before(server, call, what):
    def hook(label):
        if label == call and server.before_call is hook:
            server.before_call = None
            what()

    server.before_call = hook


def test_a_step_made_just_before_the_door_step_is_taken_back_is_kept(pc):
    server, client = pc
    index = server.add_document("photo.jpg", 100, 100)
    watcher = doors.Watcher(client)
    watcher.poll()
    server.edit(index, REMOVE.name)
    once_before(server, "engine.execute:edit.undo", lambda: server.edit(index, "Brush"))
    assert watcher.poll() is None  # the undo took the Brush, so it is redone and nothing runs
    assert picked_on(server, index) == (["Open", REMOVE.name, "Brush"], False)
    assert watcher.poll() is None


def test_a_step_made_just_after_the_door_step_is_taken_back_is_kept(pc):
    server, client = pc
    index = server.add_document("photo.jpg", 100, 100)
    watcher = doors.Watcher(client)
    watcher.poll()
    server.edit(index, REMOVE.name)
    server.calls.clear()

    def after_the_undo(label):
        if label == "engine.execute:session.inspect" and server.called("engine.execute:edit.undo"):
            server.before_call = None
            server.edit(index, "Brush")

    server.before_call = after_the_undo
    assert watcher.poll() is None
    assert picked_on(server, index) == (["Open", "Brush"], False)


def test_a_tab_switch_starts_nothing_in_the_other_document(pc):
    server, client = pc
    first = server.add_document("first.jpg", 100, 100)
    other = server.add_document("other.jpg", 100, 100)
    server.edit(other, REMOVE.name)
    server.active = first
    watcher = doors.Watcher(client)
    watcher.poll()
    server.active = other  # its top step is a door's, from before
    assert watcher.poll() is None
    server.active = first
    assert watcher.poll() is None
    assert server.docs[other]["history"] == ["Open", REMOVE.name]
    assert server.called("engine.execute:edit.undo") == []


def test_a_tab_switch_just_before_the_door_step_is_taken_back_undoes_nothing_there(pc):
    server, client = pc
    first = server.add_document("first.jpg", 100, 100)
    other = server.add_document("other.jpg", 100, 100)
    server.edit(other, "Brush")
    server.active = first
    watcher = doors.Watcher(client)
    watcher.poll()
    server.edit(first, REMOVE.name)

    def switch():
        server.active = other

    once_before(server, "engine.execute:edit.undo", switch)
    assert watcher.poll() is None
    assert picked_on(server, other) == (["Open", "Brush"], False)
    assert picked_on(server, first) == (["Open", REMOVE.name], False)


def test_no_document_is_nothing_picked(pc):
    _, client = pc
    assert doors.Watcher(client).poll() is None


def test_a_notice_is_a_title_only(pc):
    server, client = pc
    doors.notice(client, "Fugue Remove done", "good")
    assert server.notices == [{"title": "Fugue Remove done", "tone": "good"}]


@pytest.mark.parametrize("version", ["0.24.3", "0.23.1"])
def test_the_doors_command_installs_says_picks_posts_notices_and_removes_on_eof(env, tmp_path, version):
    server = FakePhotoCraft(tmp_path, version=version)
    try:
        index = server.add_document("photo.jpg", 100, 100)
        link = tmp_path / "pc-settings"
        link.mkdir()
        (link / "agent-control.token").write_text(TOKEN)
        (link / "agent-connection.json").write_text(
            json.dumps(
                {"version": 1, "port": server.port, "tokenFile": str(link / "agent-control.token"), "pid": os.getpid()}
            )
        )
        child = subprocess.Popen(
            [sys.executable, "-m", "fugue_photocraft", "doors", "--json"],
            env={**env, "PHOTOCRAFT_CONFIG_DIR": str(link)},
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        assert child.stdout and child.stdin
        assert json.loads(child.stdout.readline())["event"] == "ready"
        assert len(server.plugins) == len(doors.DOORS)
        server.edit(index, "Brush")  # let the watcher take its first look before the pick
        time.sleep(0.6)
        server.edit(index, REMOVE.name)
        assert json.loads(child.stdout.readline()) == {"event": "door", "door": "remove", "document": "0:photo.jpg"}
        child.stdin.write(json.dumps({"notice": {"title": "Fugue Remove done", "tone": "good"}}) + "\n")
        child.stdin.close()
        assert child.wait(10) == 0
        assert child.stdout.read() == ""  # a refused notice is no lost link
        child.stdout.close()
        notices = [{"title": "Fugue Remove done", "tone": "good"}] if version == "0.24.3" else []  # 0.23.1 refuses
        assert server.notices == notices
        assert server.plugins == {}
    finally:
        server.close()
