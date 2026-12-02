from __future__ import annotations

import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import fake_fugue
from fake_photocraft import FakePhotoCraft

from fugue_photocraft.control import ControlClient
from fugue_photocraft.fugue import Fugue
from fugue_photocraft.photocraft import PhotoCraft
from fugue_photocraft.pipeline import Setup


@dataclass
class World:
    server: FakePhotoCraft
    fugue_home: Path
    setup: Setup
    exchange: Path
    results: Path
    said: list[str]

    def fugue_calls(self) -> list[list[str]]:
        return fake_fugue.calls(self.fugue_home)


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    exchange = tmp_path / "exchange"
    exchange.mkdir()
    server = FakePhotoCraft(exchange)
    fugue_home = tmp_path / "fake-fugue"
    binary = fake_fugue.make(fugue_home)
    from fake_photocraft import TOKEN

    client = ControlClient.connect(server.port, TOKEN, timeout=10)
    said: list[str] = []
    setup = Setup(
        pc=PhotoCraft(client),
        fugue=Fugue(str(binary), echo=said.append),
        exchange=exchange,
        results=tmp_path / "results",
        say=said.append,
    )
    setup.results.mkdir()
    yield World(server, fugue_home, setup, exchange, setup.results, said)
    client.close()
    server.close()
