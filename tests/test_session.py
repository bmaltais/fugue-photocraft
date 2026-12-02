"""How a PhotoCraft is found: its own agent link first, then the one `launch` started."""

import json
import os
import subprocess
import sys

import fake_fugue
import pytest
from conftest import attach
from fake_photocraft import TOKEN, FakePhotoCraft

from fugue_photocraft import session
from fugue_photocraft.cli import main
from fugue_photocraft.codes import Code
from fugue_photocraft.control import ControlClient, ControlError
from fugue_photocraft.session import running_photocraft  # the real one: the fixture replaces the module's


@pytest.fixture
def settings(env):
    """PhotoCraft's settings folder in the scratch HOME (`~/.config/photocraft`)."""
    folder = session.settings_dir(env)
    folder.mkdir(parents=True)
    return folder


def publish(settings, server, *, pid=None, version=1):
    """What PhotoCraft 0.24 writes while it lets agents in."""
    token = settings / "agent-control.token"
    token.write_text(TOKEN)
    token.chmod(0o600)
    (settings / "agent-connection.json").write_text(
        json.dumps(
            {
                "version": version,
                "pid": os.getpid() if pid is None else pid,
                "port": server.port,
                "tokenFile": str(token),
                "app": "0.24.0-rc.2 (9e518a5c5, 2026-11-25)",
            }
        )
    )


def dead_pid():
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait()
    return child.pid


@pytest.fixture
def server(tmp_path):
    fake = FakePhotoCraft(tmp_path, version="0.24.0-rc.2")
    yield fake
    fake.close()


def test_the_settings_folder_follows_photocraft(tmp_path):
    assert session.settings_dir({"PHOTOCRAFT_CONFIG_DIR": "/a", "XDG_CONFIG_HOME": "/b"}) == session.Path("/a")
    assert session.settings_dir({"XDG_CONFIG_HOME": "/b", "HOME": "/h"}) == session.Path("/b/photocraft")
    assert session.settings_dir({"HOME": "/h"}) == session.Path("/h/.config/photocraft")


def test_a_live_agent_link_is_found_with_nothing_launched(env, settings, server):
    publish(settings, server)
    found = session.find(env)
    assert (found.route, found.port, found.pid) == ("agent_link", server.port, os.getpid())
    assert found.token_path == settings / "agent-control.token"
    with session.connect(found, timeout=5) as client:
        assert client.version == "0.24.0-rc.2"


def test_the_agent_link_comes_before_a_launched_session(env, settings, server, world):
    attach(env, world.server)
    assert session.find(env).route == "launch"
    publish(settings, server)
    assert session.find(env).route == "agent_link"


def test_without_a_link_the_launched_session_is_found(env, world):
    attach(env, world.server)
    found = session.find(env)
    assert (found.route, found.port) == ("launch", world.server.port)
    assert found.exchange == str(session.exchange_dir(env))


def test_a_link_left_by_a_crash_with_a_dead_pid_counts_as_not_running(env, settings, server):
    publish(settings, server, pid=dead_pid())
    with pytest.raises(session.NotLaunched) as raised:
        session.find(env)
    assert raised.value.code == Code.NOT_LAUNCHED


def test_a_link_whose_port_nothing_listens_on_counts_as_not_running(env, settings, tmp_path):
    gone = FakePhotoCraft(tmp_path)
    gone.close()
    publish(settings, gone)  # the pid is alive (ours), the port is not
    with pytest.raises(session.NotLaunched):
        session.find(env)


def test_a_stale_link_does_not_hide_a_launched_session(env, settings, server, world):
    publish(settings, server, pid=dead_pid())
    attach(env, world.server)
    assert session.find(env).route == "launch"


@pytest.mark.parametrize("text", ["not json", "[]", '{"version": 2}', '{"version": 1, "pid": "x", "port": 1}'])
def test_a_link_file_this_companion_cannot_read_counts_as_not_running(env, settings, text):
    (settings / "agent-connection.json").write_text(text)
    with pytest.raises(session.NotLaunched):
        session.find(env)


def test_a_launched_session_whose_photocraft_has_gone_is_stale(env, world):
    attach(env, world.server)
    data = json.loads(session.session_file(env).read_text())
    session.session_file(env).write_text(json.dumps({**data, "pid": dead_pid()}))
    with pytest.raises(session.NotLaunched) as raised:
        session.find(env)
    assert raised.value.code == Code.NOT_LAUNCHED


def test_nothing_to_reach_is_not_launched(env):
    with pytest.raises(session.NotLaunched) as raised:
        session.find(env)
    assert raised.value.code == Code.NOT_LAUNCHED and "fugue-photocraft launch" in str(raised.value)


def test_a_running_photocraft_that_lets_nobody_in_is_agent_link_off(env, monkeypatch):
    monkeypatch.setattr(session, "running_photocraft", lambda proc=None: True)
    with pytest.raises(session.NotLaunched) as raised:
        session.find(env)
    words = str(raised.value)
    assert raised.value.code == Code.AGENT_LINK_OFF
    assert "Edit \u203a Preferences \u203a AI Integrations\u2026" in words and "Allow Agent Control" in words
    assert "Control Port" in words


def test_a_photocraft_process_is_told_by_its_name(tmp_path):
    for pid, name in [("101", "firefox"), ("102", "photocraft-cli"), ("self", "photocraft"), ("103", "photocraft")]:
        (tmp_path / pid).mkdir()
        (tmp_path / pid / "comm").write_text(name + "\n")
    assert running_photocraft(tmp_path)
    (tmp_path / "103" / "comm").write_text("python3\n")
    assert not running_photocraft(tmp_path)


def test_status_reports_the_agent_link_off_code(env, monkeypatch, capsys):
    monkeypatch.setattr(session, "running_photocraft", lambda proc=None: True)
    assert main(["status", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["connected"] is False and report["code"] == "agent_link_off"
    assert "AI Integrations" in report["reason"]


def test_status_connects_through_the_agent_link(env, settings, server, capsys):
    publish(settings, server)
    server.add_document("nook.jpg", 100, 80, [1, 2, 3, 4])
    assert main(["status", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["connected"] is True and report["version"] == "0.24.0-rc.2" and report["code"] is None
    assert report["selection"] == {"x": 1, "y": 2, "width": 3, "height": 4}


def test_the_codes_are_a_closed_set():
    assert {code.value for code in Code} == {
        "not_launched",
        "agent_link_off",
        "not_answering",
        "unsupported_version",
        "no_document",
        "no_selection",
        "refused",
    }


# --- challenge authentication


def test_the_token_is_never_sent_and_both_proofs_are_exchanged(server):
    with ControlClient.connect(server.port, TOKEN, timeout=5):
        pass
    assert [frame["method"] for frame in server.auth_frames] == ["auth.challenge", "auth"]
    assert TOKEN not in json.dumps(server.auth_frames)
    assert len(server.auth_frames[0]["params"]["clientNonce"]) == 64
    assert len(server.auth_frames[1]["params"]["proof"]) == 64


def test_a_nonce_is_fresh_for_each_connection(server):
    for _ in range(2):
        with ControlClient.connect(server.port, TOKEN, timeout=5):
            pass
    nonces = {f["params"]["clientNonce"] for f in server.auth_frames if f["method"] == "auth.challenge"}
    assert len(nonces) == 2


def test_a_bad_server_proof_closes_without_sending_auth(tmp_path):
    impostor = FakePhotoCraft(tmp_path, forged=True)
    try:
        with pytest.raises(ControlError, match="cannot prove it is PhotoCraft"):
            ControlClient.connect(impostor.port, TOKEN, timeout=5)
        assert [frame["method"] for frame in impostor.auth_frames] == ["auth.challenge"]
    finally:
        impostor.close()


def test_a_wrong_client_proof_is_refused_by_the_server(server, monkeypatch):
    import fugue_photocraft.control as control

    real = control.proof
    monkeypatch.setattr(
        control,
        "proof",
        lambda token, label, *rest: real(token, label, *rest)[::-1] if label == "client" else real(token, label, *rest),
    )
    with pytest.raises(ControlError, match="refused the control token"):
        ControlClient.connect(server.port, TOKEN, timeout=5)


def test_a_listener_that_speaks_something_else_is_a_plain_error():
    import socket
    import threading

    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)

    def answer():
        conn, _ = listener.accept()
        conn.sendall(b"HTTP/1.1 400 Bad Request\r\n\r\n")
        conn.close()

    threading.Thread(target=answer, daemon=True).start()
    try:
        with pytest.raises(ControlError, match="does not speak"):
            ControlClient.connect(listener.getsockname()[1], TOKEN, timeout=5)
    finally:
        listener.close()


# --- the folders the pictures cross in


def run_fill(env, settings, server, tmp_path, capsys, monkeypatch, **folders):
    """A fill through the agent link, with PhotoCraft's roots as `folders` (readRoot, writeRoot) say; returns them."""
    docs = tmp_path / "Docs"
    monkeypatch.setenv("XDG_DOCUMENTS_DIR", str(docs))
    default = docs / "ArtCraft" / "Agents" / "PhotoCraft"
    default.mkdir(parents=True)
    roots = {key: str(path) for key, path in folders.items()}
    for path in folders.values():
        path.mkdir(parents=True)
    server.integrations.update(roots)
    server.root = folders.get("writeRoot", default)
    server.read_root = folders.get("readRoot", default)
    publish(settings, server)
    server.add_document("nook.jpg", 1024, 1024, [520, 240, 200, 330])
    server.psd_size = (456, 586)
    assert main(["fill", "--prompt", "a fern"]) == 0
    assert "one new layer with a mask" in capsys.readouterr().out
    assert server.docs[0]["history"] == ["Open", "Copy layer"]
    return default, server.root, server.read_root


def test_a_fill_through_the_agent_link_uses_the_default_agent_folder(
    env, settings, server, tmp_path, capsys, monkeypatch
):
    default, write, read = run_fill(env, settings, server, tmp_path, capsys, monkeypatch)
    assert write == read == default
    saved = [p for m, p in server.calls if m == "app.save"]
    assert saved and all(p["path"].startswith("fugue-photocraft/") for p in saved)
    opened = [p for m, p in server.calls if m == "app.open"]
    assert opened and all(p["path"].startswith("fugue-photocraft/") for p in opened)
    canvas_import = next(c for c in fake_fugue.calls(env["fg_home"]) if c[:2] == ["canvas", "import"])
    assert canvas_import[2].startswith(str(default / "fugue-photocraft"))
    assert list(default.iterdir()) == []  # our files and our subfolder are gone


def test_a_fill_through_the_agent_link_uses_the_folders_the_person_chose(
    env, settings, server, tmp_path, capsys, monkeypatch
):
    reads, writes = tmp_path / "in", tmp_path / "out"
    _, write, read = run_fill(env, settings, server, tmp_path, capsys, monkeypatch, readRoot=reads, writeRoot=writes)
    assert (write, read) == (writes, reads) and list(writes.iterdir()) == [] and list(reads.iterdir()) == []
    exported = next(c for c in fake_fugue.calls(env["fg_home"]) if c[:2] == ["canvas", "export"])
    assert exported[3].startswith(str(reads / "fugue-photocraft"))  # Fugue's result goes where PhotoCraft reads


def test_a_root_that_is_not_a_folder_is_said_so(env, settings, server, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DOCUMENTS_DIR", str(tmp_path / "Docs"))
    server.integrations["readRoot"] = str(tmp_path / "missing")
    publish(settings, server)
    with (
        session.connect(session.find(env), timeout=5) as client,
        pytest.raises(ControlError, match=r"agent folder .*missing \(readRoot\)"),
    ):
        session.hand_over(session.find(env), client, env)


def test_the_default_agent_folder_follows_the_documents_folder(tmp_path):
    tail = "ArtCraft/Agents/PhotoCraft"
    assert session.default_agent_folder({"XDG_DOCUMENTS_DIR": "/d", "HOME": "/h"}) == session.Path("/d") / tail
    assert session.default_agent_folder({"HOME": str(tmp_path)}) == tmp_path / "Documents" / tail
    config = tmp_path / ".config"
    config.mkdir()
    (config / "user-dirs.dirs").write_text('XDG_DOWNLOAD_DIR="$HOME/dl"\nXDG_DOCUMENTS_DIR="$HOME/Papers"\n')
    assert session.default_agent_folder({"HOME": str(tmp_path)}) == tmp_path / "Papers" / tail


def test_a_fill_on_0_24_saves_the_selection_into_the_copy(env, settings, server, tmp_path, capsys, monkeypatch):
    """0.24's duplicate starts without the selection; the person's document saves it into the copy."""
    assert server.duplicate_keeps_selection is False
    run_fill(env, settings, server, tmp_path, capsys, monkeypatch)
    saves = [p for m, p in server.calls if m == "engine.execute:select.saveSelection"]
    assert saves and saves[0]["document"] == 1
