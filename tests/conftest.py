from __future__ import annotations

import json
import os
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import fake_fugue
import fake_photocraft_bin
from fake_photocraft import TOKEN, FakePhotoCraft
from inprocess_fugue import FakeFugue

from fugue_photocraft import cli, session
from fugue_photocraft.control import ControlClient
from fugue_photocraft.fugue import Fugue
from fugue_photocraft.photocraft import PhotoCraft
from fugue_photocraft.pipeline import Setup
from fugue_photocraft.variations import Store, Variations


@dataclass
class World:
    server: FakePhotoCraft
    fugue_home: Path
    setup: Setup
    exchange: Path
    results: Path
    said: list[str]
    store: Store

    def variations(self) -> Variations:
        """pick, keep and discard on this world's PhotoCraft, opening files from the exchange folder."""
        return Variations(self.setup.pc, self.store, self.exchange)

    def fugue_calls(self) -> list[list[str]]:
        return fake_fugue.calls(self.fugue_home)


def fugue_class(request: pytest.FixtureRequest) -> type[Fugue]:
    """Fugue answered in process, unless the test is marked real_fugue and wants the fake as a process."""
    return Fugue if request.node.get_closest_marker("real_fugue") else FakeFugue


@pytest.fixture
def world(tmp_path: Path, request: pytest.FixtureRequest) -> Iterator[World]:
    exchange = tmp_path / "exchange"
    exchange.mkdir()
    server = FakePhotoCraft(exchange)
    fugue_home = tmp_path / "fake-fugue"
    binary = fake_fugue.make(fugue_home)
    client = ControlClient.connect(server.port, TOKEN, timeout=10)
    said: list[str] = []
    setup = Setup(
        pc=PhotoCraft(client),
        fugue=fugue_class(request)(str(binary), echo=said.append),
        exchange=exchange,
        results=tmp_path / "results",
        say=said.append,
        store=Store(tmp_path / "jobs", tmp_path / "kept"),
    )
    setup.results.mkdir()
    assert setup.store is not None
    yield World(server, fugue_home, setup, exchange, setup.results, said, setup.store)
    client.close()
    server.close()


@pytest.fixture(autouse=True)
def no_photocraft_process(monkeypatch):
    """Whatever PhotoCraft is running on this machine is not part of a test."""
    monkeypatch.setattr(session, "running_photocraft", lambda proc=None: False)


@pytest.fixture
def env(tmp_path, monkeypatch, request):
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
    if not request.node.get_closest_marker("real_fugue"):
        monkeypatch.setattr(cli, "Fugue", FakeFugue)
    for key in ("PHOTOCRAFT_CONFIG_DIR", "XDG_CONFIG_HOME", "XDG_DOCUMENTS_DIR"):
        monkeypatch.delenv(key, raising=False)  # the person's own settings are never the test's
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    return {**values, "pc_home": tmp_path / "pc-home", "fg_home": tmp_path / "fg-home"}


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
