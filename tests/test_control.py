import socket
import time

import pytest
from fake_photocraft import TOKEN, FakePhotoCraft

from fugue_photocraft import control
from fugue_photocraft.control import (
    SUPPORTED_VERSIONS,
    ControlClient,
    ControlError,
    NotReachable,
    UnsupportedVersion,
    check_version,
    series,
)


@pytest.fixture
def server(tmp_path):
    fake = FakePhotoCraft(tmp_path)
    yield fake
    fake.close()


def test_the_version_table_names_series_not_patch_levels():
    assert series("0.23.1") == "0.23"
    assert series("0.23.9") == "0.23"
    assert "0.23" in SUPPORTED_VERSIONS


@pytest.mark.parametrize("version", ["0.23.0", "0.23.1", "0.23.12"])
def test_a_supported_series_is_accepted(version):
    check_version(version)


@pytest.mark.parametrize("version", ["0.22.4", "0.25.0", "1.0.0", "nonsense"])
def test_another_series_is_refused_in_plain_words(version):
    with pytest.raises(UnsupportedVersion, match=f"PhotoCraft {version} is not supported.*0.23.x, 0.24.x"):
        check_version(version)


def test_connect_reads_the_version(server):
    with ControlClient.connect(server.port, TOKEN, timeout=5) as client:
        assert client.version == "0.23.1"


def test_connect_refuses_an_unsupported_photocraft(server):
    server.version = "0.25.0"
    with pytest.raises(UnsupportedVersion, match=r"0\.25\.0 is not supported"):
        ControlClient.connect(server.port, TOKEN, timeout=5)


def test_a_wrong_token_is_a_plain_error(server):
    with pytest.raises(ControlError, match="cannot prove it is PhotoCraft"):
        ControlClient.connect(server.port, "00" * 32, timeout=5)


def test_nothing_listening_is_a_plain_error():
    with pytest.raises(NotReachable, match="does not answer on port 1"):
        ControlClient.connect(1, TOKEN, timeout=1)


def test_a_refused_call_carries_photocrafts_words(server):
    with (
        ControlClient.connect(server.port, TOKEN, timeout=5) as client,
        pytest.raises(ControlError, match="no selection"),
    ):
        server.add_document("a.jpg", 10, 10)
        client.execute("select.saveSelection", {"name": "x"})


def test_a_token_file_is_read(server, tmp_path):
    token = tmp_path / "token"
    token.write_text(TOKEN + "\n")
    with ControlClient.connect_with_token_file(server.port, token, timeout=5) as client:
        assert client.version == "0.23.1"
    with pytest.raises(ControlError, match="cannot be read"):
        ControlClient.connect_with_token_file(server.port, tmp_path / "missing", timeout=5)


def test_a_call_after_a_long_silence_reconnects_first(server, monkeypatch):
    server.idle_close = 0.3
    monkeypatch.setattr(control, "IDLE_RECONNECT", 0.1)
    with ControlClient.connect(server.port, TOKEN, timeout=5) as client:
        time.sleep(0.5)  # PhotoCraft has closed the quiet connection meanwhile
        assert client.call("ui.inspect")["updates"]["currentVersion"] == "0.23.1"
    assert server.connections == 2


def test_without_the_reconnect_a_closed_connection_is_a_plain_error(server, monkeypatch):
    server.idle_close = 0.3
    monkeypatch.setattr(control, "IDLE_RECONNECT", 60.0)
    with ControlClient.connect(server.port, TOKEN, timeout=5) as client:
        time.sleep(0.5)
        with pytest.raises(ControlError, match=r"closed the connection|broke"):
            client.call("ui.inspect")


def test_closing_a_dropped_connection_with_unsent_bytes_is_quiet(server):
    client = ControlClient.connect(server.port, TOKEN, timeout=5)
    client._file.write(b"unsent")
    client._sock.shutdown(socket.SHUT_RDWR)
    client.close()  # flushing onto the dead socket fails; that must not replace the error that ended the work
