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


def test_a_pick_is_found_once_and_its_step_deleted(pc):
    server, client = pc
    index = server.add_document("photo.jpg", 100, 100)
    watcher = doors.Watcher(client)
    assert watcher.poll() is None  # the first look
    server.edit(index, "Brush")
    assert watcher.poll() is None
    server.edit(index, REMOVE.name)
    assert watcher.poll() == REMOVE
    assert server.docs[index]["history"] == ["Open", "Brush"]
    assert watcher.poll() is None


def test_a_door_step_from_before_the_first_look_is_left_alone(pc):
    server, client = pc
    index = server.add_document("photo.jpg", 100, 100)
    server.edit(index, REMOVE.name)
    watcher = doors.Watcher(client)
    assert watcher.poll() is None and watcher.poll() is None
    assert server.docs[index]["history"] == ["Open", REMOVE.name]
    server.edit(index, REMOVE.name)  # picked again, now that someone listens
    assert watcher.poll() == REMOVE
    assert server.docs[index]["history"] == ["Open", REMOVE.name]
    assert watcher.poll() is None  # the old step on top is not a new pick


def test_no_document_is_nothing_picked(pc):
    _, client = pc
    assert doors.Watcher(client).poll() is None


def test_a_notice_is_a_title_only(pc):
    server, client = pc
    doors.notice(client, "Fugue Remove done", "good")
    assert server.notices == [{"title": "Fugue Remove done", "tone": "good"}]


def test_the_doors_command_installs_says_picks_posts_notices_and_removes_on_eof(env, tmp_path):
    server = FakePhotoCraft(tmp_path, version="0.24.3")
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
        assert json.loads(child.stdout.readline()) == {"event": "door", "door": "remove"}
        child.stdin.write(json.dumps({"notice": {"title": "Fugue Remove done", "tone": "good"}}) + "\n")
        child.stdin.close()
        assert child.wait(10) == 0
        child.stdout.close()
        assert server.notices == [{"title": "Fugue Remove done", "tone": "good"}]
        assert server.plugins == {}
    finally:
        server.close()
