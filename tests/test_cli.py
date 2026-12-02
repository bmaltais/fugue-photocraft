import json
import os
import signal
import stat
import threading
import time
from pathlib import Path

import fake_fugue
import fake_photocraft_bin
import pytest
from fake_photocraft import TOKEN

from fugue_photocraft import session
from fugue_photocraft.cli import main, split_passthrough
from fugue_photocraft.control import UnsupportedVersion


@pytest.fixture
def env(tmp_path, monkeypatch):
    """A person's environment with private runtime and cache folders, and fake photocraft and fugue."""
    runtime, cache = tmp_path / "run", tmp_path / "cache"
    runtime.mkdir(mode=0o700)
    fake_pc = fake_photocraft_bin.make(tmp_path / "pc-home")
    fake_fg = fake_fugue.make(tmp_path / "fg-home")
    values = {
        "XDG_RUNTIME_DIR": str(runtime),
        "XDG_CACHE_HOME": str(cache),
        "PHOTOCRAFT_BIN": str(fake_pc),
        "FUGUE_BIN": str(fake_fg),
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
    }
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    return {**values, "pc_home": tmp_path / "pc-home", "fg_home": tmp_path / "fg-home"}


def stop_fake_photocraft(home):
    for entry in os.scandir("/proc"):
        if entry.name.isdigit():
            try:
                cmdline = Path(f"/proc/{entry.name}/cmdline").read_bytes().split(b"\0")
            except OSError:
                continue
            if str(home / "photocraft").encode() in cmdline:
                os.kill(int(entry.name), signal.SIGKILL)


@pytest.fixture
def launched(env):
    """Launch through the real `launch`, then stop the process it started."""
    started = session.launch(["--", "photo.jpg"][1:], env)
    yield started
    os.kill(started.pid, signal.SIGKILL)


def test_arguments_after_two_dashes_go_to_photocraft():
    assert split_passthrough(["launch", "--", "a.jpg", "--safe-gpu"]) == (["launch"], ["a.jpg", "--safe-gpu"])
    assert split_passthrough(["fill", "--prompt", "x"]) == (["fill", "--prompt", "x"], [])


def test_launch_starts_photocraft_with_a_private_token_and_the_exchange_folder(env, launched):
    args = json.loads((env["pc_home"] / "args.json").read_text())
    exchange = session.exchange_dir(env)
    assert args[args.index("--control") + 1] == str(launched.port)
    assert args[args.index("--automation-read-root") + 1] == str(exchange)
    assert args[args.index("--automation-write-root") + 1] == str(exchange)
    assert args[-1] == "photo.jpg"
    token = session.runtime_dir(env) / "token"
    assert stat.S_IMODE(token.stat().st_mode) == 0o600 and len(token.read_text()) == 64
    assert stat.S_IMODE(session.runtime_dir(env).stat().st_mode) == 0o700
    assert session.load(env) == launched


def test_launch_passes_the_arguments_after_two_dashes(env):
    code = main(["launch", "--", "photo.jpg", "--safe-gpu"])
    started = session.load(env)
    try:
        assert code == 0
        assert json.loads((env["pc_home"] / "args.json").read_text())[-2:] == ["photo.jpg", "--safe-gpu"]
    finally:
        os.kill(started.pid, signal.SIGKILL)


def test_launch_says_so_when_photocraft_leaves_at_once(env, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_PC_EXIT", "0")
    assert main(["launch"]) == 1
    assert "exited (code 0) without opening its control port" in capsys.readouterr().err


def test_launch_refuses_an_unsupported_photocraft(env):
    try:
        with pytest.raises(UnsupportedVersion, match=r"0\.24\.0 is not supported"):
            session.launch([], {**env, "FAKE_PC_VERSION": "0.24.0"})
    finally:
        stop_fake_photocraft(env["pc_home"])  # it is left running by design: it is the person's PhotoCraft


def test_fill_without_launch_is_a_plain_error(env, capsys):
    assert main(["fill", "--prompt", "x"]) == 1
    assert "was not started by `fugue-photocraft launch`" in capsys.readouterr().err


def test_fill_when_photocraft_has_gone_says_how_to_start_it(env, capsys):
    exchange = session.exchange_dir(env)
    token = session.runtime_dir(env) / "token"
    session.ensure_token(token)
    port = session.free_port()
    session.session_file(env).write_text(
        json.dumps({"port": port, "token_file": str(token), "exchange": str(exchange)})
    )
    assert main(["fill", "--prompt", "x"]) == 1
    assert "launch" in capsys.readouterr().err


def attach(env, world_server):
    exchange = session.exchange_dir(env)
    (session.runtime_dir(env) / "token").write_text(TOKEN)
    (session.runtime_dir(env) / "token").chmod(0o600)
    world_server.root = exchange
    session.session_file(env).write_text(
        json.dumps(
            {
                "port": world_server.port,
                "token_file": str(session.runtime_dir(env) / "token"),
                "exchange": str(exchange),
            }
        )
    )


def test_fill_end_to_end_through_the_command_line(env, world, capsys):
    attach(env, world.server)
    world.server.add_document("nook.jpg", 1024, 1024, [520, 240, 200, 330])
    world.server.psd_size = (456, 586)
    assert main(["fill", "--prompt", "a fern", "--seed", "3"]) == 0
    out = capsys.readouterr().out
    assert "one new layer with a mask" in out and "Undo once" in out
    assert world.server.docs[0]["history"] == ["Open", "Copy layer"]


def test_fill_with_no_selection_exits_with_one_and_says_why(env, world, capsys):
    attach(env, world.server)
    world.server.add_document("nook.jpg", 1024, 1024)
    assert main(["fill", "--prompt", "a fern"]) == 1
    assert "There is no selection" in capsys.readouterr().err


def test_fill_needs_a_prompt(env, capsys):
    with pytest.raises(SystemExit) as caught:
        main(["fill"])
    assert caught.value.code == 2


def test_fill_without_fugue_says_so(env, world, monkeypatch, capsys):
    attach(env, world.server)
    monkeypatch.delenv("FUGUE_BIN")
    monkeypatch.setenv("PATH", "/nonexistent")
    world.server.add_document("nook.jpg", 1024, 1024, [1, 1, 5, 5])
    assert main(["fill", "--prompt", "x"]) == 1
    assert "no `fugue` on PATH" in capsys.readouterr().err


def test_ctrl_c_exits_130_and_leaves_the_document_as_it_was(env, world, capsys):
    attach(env, world.server)
    world.server.add_document("nook.jpg", 1024, 1024, [520, 240, 200, 330])
    (env["fg_home"] / "mode").write_text("slow")

    def interrupt():
        for _ in range(200):
            if (env["fg_home"] / "started").exists():
                break
            time.sleep(0.05)
        os.kill(os.getpid(), signal.SIGINT)

    before = signal.getsignal(signal.SIGINT)
    threading.Thread(target=interrupt).start()
    assert main(["fill", "--prompt", "a fern"]) == 130
    assert signal.getsignal(signal.SIGINT) is before  # the handler is put back
    assert "Cancelled" in capsys.readouterr().err
    assert (env["fg_home"] / "interrupted").exists()
    assert world.server.names() == ["nook.jpg"] and world.server.docs[0]["history"] == ["Open"]
