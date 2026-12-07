"""Which PhotoCraft `launch` starts: $PHOTOCRAFT_BIN, else the menu's desktop entry, else `photocraft` on PATH."""

from __future__ import annotations

import pytest

from fugue_photocraft import session
from fugue_photocraft.session import DESKTOP_ENTRY, NotLaunched, exec_command, photocraft_binary


def program(path, mode=0o755):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n")
    path.chmod(mode)
    return path


def desktop_entry(data_dir, exec_line):
    entry = data_dir / "applications" / DESKTOP_ENTRY
    entry.parent.mkdir(parents=True, exist_ok=True)
    entry.write_text(f"[Desktop Entry]\nType=Application\nName=PhotoCraft\nExec={exec_line}\n")
    return entry


@pytest.fixture
def machine(tmp_path):
    """A home with no menu entry and a `photocraft` on PATH, the old package's place."""
    on_path = program(tmp_path / "bin" / "photocraft")
    environ = {
        "HOME": str(tmp_path / "home"),
        "XDG_DATA_HOME": str(tmp_path / "data"),
        "XDG_DATA_DIRS": f"{tmp_path / 'local-share'}:{tmp_path / 'share'}",
        "PATH": str(on_path.parent),
    }
    return tmp_path, environ, on_path


def test_photocraft_bin_wins_over_everything(machine):
    tmp, environ, _ = machine
    desktop_entry(tmp / "data", str(program(tmp / "apps" / "menu.AppImage")))
    mine = program(tmp / "mine" / "photocraft")
    assert photocraft_binary({**environ, "PHOTOCRAFT_BIN": str(mine)}) == session.Binary((str(mine),), "PHOTOCRAFT_BIN")


def test_a_photocraft_bin_that_cannot_run_is_an_error(machine):
    tmp, environ, _ = machine
    with pytest.raises(NotLaunched, match="PHOTOCRAFT_BIN"):
        photocraft_binary({**environ, "PHOTOCRAFT_BIN": str(tmp / "missing")})


def test_the_menu_entry_wins_over_path(machine):
    tmp, environ, _ = machine
    appimage = program(tmp / "Applications" / "photocraft-0.24.2-linux-x86_64.AppImage")
    desktop_entry(tmp / "data", f'"{appimage}" %F')
    assert photocraft_binary(environ) == session.Binary((str(appimage),), "desktop_entry")


def test_the_data_home_entry_wins_over_the_data_dirs_and_the_dirs_go_in_order(machine):
    tmp, environ, _ = machine
    first, second, third = (program(tmp / "apps" / name) for name in ("home", "local", "system"))
    desktop_entry(tmp / "share", str(third))
    desktop_entry(tmp / "local-share", str(second))
    assert photocraft_binary(environ).path == str(second)
    desktop_entry(tmp / "data", str(first))
    assert photocraft_binary(environ).path == str(first)


def test_a_menu_entry_whose_program_is_missing_or_not_executable_falls_back_to_path(machine):
    tmp, environ, on_path = machine
    entry = desktop_entry(tmp / "data", f'"{tmp / "gone.AppImage"}" %F')
    assert photocraft_binary(environ) == session.Binary((str(on_path),), "PATH")
    desktop_entry(tmp / "data", str(program(tmp / "apps" / "plain.AppImage", mode=0o644)))
    assert photocraft_binary(environ).source == "PATH"
    entry.write_text("[Desktop Entry]\nName=PhotoCraft\n")  # no Exec at all
    assert photocraft_binary(environ).source == "PATH"


def test_nothing_found_says_what_to_do(machine):
    _, environ, on_path = machine
    on_path.unlink()
    with pytest.raises(NotLaunched, match=r"no `photocraft` on PATH\. Set PHOTOCRAFT_BIN"):
        photocraft_binary(environ)


def test_xdg_defaults_are_home_local_share_then_usr(tmp_path):
    appimage = program(tmp_path / "pc.AppImage")
    desktop_entry(tmp_path / ".local" / "share", str(appimage))
    assert photocraft_binary({"HOME": str(tmp_path), "PATH": str(tmp_path / "none")}).path == str(appimage)


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ('"/home/me/Applications/pc.AppImage" %F', ["/home/me/Applications/pc.AppImage"]),
        ('"/opt/Photo Craft/pc" --x %U', ["/opt/Photo Craft/pc", "--x"]),
        ('"/opt/Photo\\sCraft/pc" %f', ["/opt/Photo Craft/pc"]),
        ('env "A=\\\\$HOME" pc --pct=100%% %u', ["env", "A=$HOME", "pc", "--pct=100%"]),
    ],
)
def test_exec_is_read_per_the_desktop_entry_spec(line, expected):
    assert exec_command(f"[Desktop Action New]\nExec=other\n[Desktop Entry]\nExec={line}\n") == expected


def test_exec_from_an_action_group_is_not_the_entry():
    assert exec_command("[Desktop Action New]\nExec=other --new\n") == []


def test_the_menu_entry_arguments_come_before_launch_arguments(machine):
    tmp, environ, _ = machine
    appimage = program(tmp / "pc.AppImage")
    desktop_entry(tmp / "data", f"{appimage} --safe-gpu %F")
    assert photocraft_binary(environ).command == (str(appimage), "--safe-gpu")
