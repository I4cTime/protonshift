"""Tests for the Lutris side of Diagnose: settings in, findings out.

Each test builds a fake Lutris install and game under tmp_path and hands
``check_lutris`` a merged config directly. The system folders it probes (umu,
system Wine builds, the Flatpak sandbox list) are pointed into tmp_path so the
machine running the tests doesn't matter.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from protonshift.core import lutris, lutris_check
from protonshift.core.lutris import LutrisGame, LutrisInstall
from protonshift.core.lutris_check import check_lutris, covered
from protonshift.core.lutris_config import LutrisConfig


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lutris, "UMU_SYSTEM_DIRS", (tmp_path / "sys-share",))
    monkeypatch.setattr(lutris_check, "SYSTEM_WINE_PATHS", {"winehq-staging": str(tmp_path / "opt-staging" / "wine")})
    monkeypatch.setattr(lutris_check, "SYSTEM_WINE_LIB", tmp_path / "usr-lib")
    monkeypatch.setattr(lutris_check, "SANDBOX_DIRS", (tmp_path / "sandboxed",))


def _tools(*names: str) -> Callable[[str], bool]:
    return lambda name: name in names


def _touch(path: Path, mode: int = 0o644) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("", encoding="utf-8")
    path.chmod(mode)
    return path


def _install(tmp_path: Path, *, flatpak: bool = False, umu: bool = True, **settings: str) -> LutrisInstall:
    data = tmp_path / "lutris"
    (data / "runners" / "wine").mkdir(parents=True, exist_ok=True)
    install = LutrisInstall(data_dir=data, config_dir=data, flatpak=flatpak, settings=settings)
    if umu:
        _touch(install.runtime_dir / "umu" / "umu-run", 0o755)
    return install


def _game(tmp_path: Path, runner: str = "wine", *, directory: Path | str | None = None,
          install: LutrisInstall | None = None) -> LutrisGame:
    install = install or _install(tmp_path)
    if directory is None:
        directory = tmp_path / "Games" / "game"
        directory.mkdir(parents=True, exist_ok=True)
    return LutrisGame("game", "Game", None, None, runner=runner, directory=str(directory),
                      config_path=install.games_dir / "game-1.yml", install=install)


def _config(tmp_path: Path, runner: str = "wine", **fields: Any) -> LutrisConfig:
    """A config whose program exists in the game folder and whose prefix is set up."""
    if "exe" not in fields:
        fields["exe"] = str(_touch(tmp_path / "Games" / "game" / "game.exe", 0o755))
    if runner == "wine" and "prefix" not in fields:
        prefix = tmp_path / "prefix"
        _touch(prefix / "user.reg")
        fields["prefix"] = str(prefix)
    return LutrisConfig(runner=runner, **fields)


def _levels(findings: list[dict[str, Any]]) -> dict[str, str]:
    return {f["id"]: f["level"] for f in findings}


def _run(game: LutrisGame, config: LutrisConfig | None, tools: Callable[[str], bool] | None = None,
         proton_dirs: list[Path] | None = None) -> dict[str, str]:
    return _levels(check_lutris(game=game, config=config, tool_exists=tools or _tools(), proton_dirs=proton_dirs))


# --- runners ----------------------------------------------------------------------


def test_covered() -> None:
    assert covered("wine") and covered("linux")
    assert not any(covered(r) for r in ("steam", "flatpak", "dosbox", "libretro", ""))


@pytest.mark.parametrize("runner", ["steam", "dosbox", ""])
def test_uncovered_runner_is_one_info_row(tmp_path: Path, runner: str) -> None:
    game = _game(tmp_path, runner, directory=tmp_path / "gone")
    findings = check_lutris(game=game, config=None, tool_exists=_tools())
    assert [(f["id"], f["level"]) for f in findings] == [("lutris-not-covered", "info")]


def test_healthy_wine_game(tmp_path: Path) -> None:
    game = _game(tmp_path)
    findings = check_lutris(game=game, config=_config(tmp_path, prefix_command="gamemoderun"),
                            tool_exists=_tools("gamemoderun"))
    assert _levels(findings) == {
        "lutris-no-log": "info", "lutris-folder-ok": "ok", "lutris-exe-ok": "ok", "lutris-wine-ok": "ok",
        "lutris-prefix-ok": "ok", "lutris-prefix-command-ok": "ok",
    }
    assert [f["level"] for f in findings] == ["info"] + ["ok"] * 5  # most serious first
    for f in findings:
        assert f["id"].startswith("lutris-") and f["actions"] == ()
        for text in (f["title"], f["detail"], f["fix"]):
            assert "\u2014" not in text and "\u2013" not in text


def test_healthy_native_game_has_no_wine_rows(tmp_path: Path) -> None:
    game = _game(tmp_path, "linux")
    assert _run(game, _config(tmp_path, "linux")) == {
        "lutris-no-log": "info", "lutris-folder-ok": "ok", "lutris-exe-ok": "ok",
    }


# --- settings that can't be read --------------------------------------------------


def test_unreadable_settings_still_check_the_folder(tmp_path: Path) -> None:
    game = _game(tmp_path, directory=tmp_path / "gone")
    assert _run(game, None) == {
        "lutris-settings-unchecked": "info", "lutris-folder-missing": "warn", "lutris-no-log": "info",
    }


def test_missing_settings_file(tmp_path: Path) -> None:
    game = _game(tmp_path)
    found = _run(game, LutrisConfig(runner="wine", game_file_found=False))
    assert found == {"lutris-settings-missing": "error", "lutris-folder-ok": "ok", "lutris-no-log": "info"}


# --- the game folder and its program --------------------------------------------------


def test_folder_gone_with_the_program_in_it(tmp_path: Path) -> None:
    game = _game(tmp_path, directory=tmp_path / "gone")
    found = _run(game, _config(tmp_path, exe="bin/game.exe"))
    assert found["lutris-folder-missing"] == "error"
    assert "lutris-exe-missing" not in found  # the folder's finding says it


def test_folder_gone_with_the_program_elsewhere(tmp_path: Path) -> None:
    game = _game(tmp_path, directory=tmp_path / "gone")
    found = _run(game, _config(tmp_path))
    assert (found["lutris-folder-missing"], found["lutris-exe-ok"]) == ("info", "ok")


def test_no_folder_recorded(tmp_path: Path) -> None:
    game = _game(tmp_path, directory="")
    found = _run(game, _config(tmp_path))
    assert not any(i.startswith("lutris-folder") for i in found)
    assert found["lutris-exe-ok"] == "ok"


def test_program_unset_or_gone(tmp_path: Path) -> None:
    game = _game(tmp_path)
    assert _run(game, _config(tmp_path, exe=""))["lutris-exe-unset"] == "error"
    assert _run(game, _config(tmp_path, exe=str(tmp_path / "nope.exe")))["lutris-exe-missing"] == "error"
    assert _run(game, _config(tmp_path, exe="nope.exe"))["lutris-exe-missing"] == "error"  # relative to the folder


def test_wine_program_matches_without_case(tmp_path: Path) -> None:
    _touch(tmp_path / "Games" / "game" / "Bin" / "Game.EXE")
    game = _game(tmp_path)
    assert _run(game, _config(tmp_path, exe="bin/game.exe"))["lutris-exe-ok"] == "ok"
    # a native game's path is taken as written (runners/linux.py has no case fix)
    _touch(tmp_path / "Games" / "game" / "Run.sh", 0o755)
    assert _run(_game(tmp_path, "linux"), _config(tmp_path, "linux", exe="run.sh"))["lutris-exe-missing"] == "error"


def test_native_program_must_be_executable(tmp_path: Path) -> None:
    script = _touch(tmp_path / "Games" / "game" / "start.sh", 0o644)
    game = _game(tmp_path, "linux")
    found = _run(game, _config(tmp_path, "linux", exe=str(script)))
    assert found["lutris-exe-not-executable"] == "error"
    script.chmod(0o755)
    assert _run(game, _config(tmp_path, "linux", exe="start.sh"))["lutris-exe-ok"] == "ok"


def test_native_program_on_the_path(tmp_path: Path) -> None:
    game = _game(tmp_path, "linux", directory="")
    assert _run(game, _config(tmp_path, "linux", exe="supertux2"), _tools("supertux2"))["lutris-exe-ok"] == "ok"
    assert _run(game, _config(tmp_path, "linux", exe="supertux2"))["lutris-exe-missing"] == "error"
    # a relative path with no folder depends on where Lutris runs
    assert _run(game, _config(tmp_path, "linux", exe="bin/x"))["lutris-exe-unchecked"] == "info"
    wine_game = _game(tmp_path, directory="")
    assert _run(wine_game, _config(tmp_path, exe="game.exe"))["lutris-exe-unchecked"] == "info"


# --- the Wine build ---------------------------------------------------------------------


def test_default_build_needs_umu(tmp_path: Path) -> None:
    game = _game(tmp_path)
    assert _run(game, _config(tmp_path))["lutris-wine-ok"] == "ok"
    assert "lutris-umu-missing" not in _run(game, _config(tmp_path))

    no_umu = _game(tmp_path / "b", install=_install(tmp_path / "b", umu=False))
    found = _run(no_umu, _config(tmp_path))
    assert found["lutris-umu-missing"] == "warn" and "lutris-wine-ok" not in found
    assert _run(no_umu, _config(tmp_path), _tools("umu-run"))["lutris-wine-ok"] == "ok"  # on the PATH

    off = _game(tmp_path / "c", install=_install(tmp_path / "c", umu=False, auto_update_runtime="False"))
    assert _run(off, _config(tmp_path))["lutris-umu-missing"] == "error"


def test_umu_in_a_system_folder_or_custom_path(tmp_path: Path) -> None:
    _touch(tmp_path / "sys-share" / "umu" / "umu_run.py")
    game = _game(tmp_path, install=_install(tmp_path, umu=False))
    assert _run(game, _config(tmp_path))["lutris-wine-ok"] == "ok"
    custom = _install(tmp_path / "b", umu=False, umu_path=str(tmp_path / "my-umu"))
    _touch(tmp_path / "my-umu" / "umu-run")
    assert _run(_game(tmp_path / "b", install=custom), _config(tmp_path))["lutris-wine-ok"] == "ok"


def test_lutris_wine_build(tmp_path: Path) -> None:
    install = _install(tmp_path)
    _touch(install.wine_dir / "wine-ge-8-26-x86_64" / "bin" / "wine")
    game = _game(tmp_path, install=install)
    found = _run(game, _config(tmp_path, wine_version="wine-ge-8-26-x86_64", arch="win32"), proton_dirs=[])
    assert found["lutris-wine-ok"] == "ok"
    assert "lutris-proton-32bit" not in found and "lutris-umu-missing" not in found


def test_build_gone_falls_back_to_the_default(tmp_path: Path) -> None:
    game = _game(tmp_path)
    found = _run(game, _config(tmp_path, wine_version="lutris-7.2"), proton_dirs=[])
    assert found["lutris-wine-gone"] == "warn" and "lutris-wine-ok" not in found

    off = _game(tmp_path / "b", install=_install(tmp_path / "b", umu=False, auto_update_runtime="false"))
    found = _run(off, _config(tmp_path, wine_version="lutris-7.2"), proton_dirs=[])
    assert (found["lutris-wine-gone"], found["lutris-umu-missing"]) == ("error", "error")


def test_build_not_found_without_steam_list_is_unchecked(tmp_path: Path) -> None:
    found = _run(_game(tmp_path), _config(tmp_path, wine_version="GE-Proton9-20"), proton_dirs=None)
    assert found["lutris-wine-unchecked"] == "info" and "lutris-wine-gone" not in found


def test_proton_build_in_steam(tmp_path: Path) -> None:
    steamapps = tmp_path / "Steam" / "steamapps"
    build = steamapps / "common" / "Proton 9.0 (Beta)"
    _touch(build / "proton")
    game = _game(tmp_path)
    cfg = _config(tmp_path, wine_version="Proton 9.0 (Beta)")
    assert _run(game, cfg, proton_dirs=[steamapps])["lutris-wine-broken"] == "error"  # no wine in it
    _touch(build / "files" / "bin" / "wine")
    assert _run(game, cfg, proton_dirs=[steamapps])["lutris-wine-ok"] == "ok"
    assert _run(game, replace(cfg, arch="win32"), proton_dirs=[steamapps])["lutris-proton-32bit"] == "error"
    # compatibilitytools.d holds builds directly, not under common/
    tools = tmp_path / "Steam" / "compatibilitytools.d"
    _touch(tools / "GE-Proton9-20" / "proton")
    _touch(tools / "GE-Proton9-20" / "files" / "bin" / "wine")
    found = _run(game, replace(cfg, wine_version="GE-Proton9-20"), proton_dirs=[steamapps, tools])
    assert found["lutris-wine-ok"] == "ok"


def test_proton_build_in_lutris_folder_needs_umu(tmp_path: Path) -> None:
    install = _install(tmp_path, umu=False)
    _touch(install.wine_dir / "GE-Proton9-20" / "proton")
    _touch(install.wine_dir / "GE-Proton9-20" / "files" / "bin" / "wine")
    found = _run(_game(tmp_path, install=install), _config(tmp_path, wine_version="GE-Proton9-20"), proton_dirs=[])
    assert found["lutris-umu-missing"] == "warn" and "lutris-wine-ok" not in found


def test_32_bit_prefix_with_the_default_build(tmp_path: Path) -> None:
    found = _run(_game(tmp_path), _config(tmp_path, arch="win32"))
    assert found["lutris-proton-32bit"] == "error"
    assert "lutris-proton-32bit" not in _run(_game(tmp_path), _config(tmp_path, arch="win64"))


def test_custom_build(tmp_path: Path) -> None:
    game = _game(tmp_path)
    found = _run(game, _config(tmp_path, wine_version="custom"))
    assert found["lutris-wine-custom-empty"] == "error"
    assert not any(i.startswith(("lutris-wine-ok", "lutris-umu")) for i in found)
    wine = _touch(tmp_path / "custom" / "bin" / "wine")
    assert _run(game, _config(tmp_path, wine_version="custom", custom_wine_path=str(wine)))["lutris-wine-ok"] == "ok"
    found = _run(game, _config(tmp_path, wine_version="custom", custom_wine_path=str(tmp_path / "gone" / "wine")))
    assert found["lutris-wine-gone"] == "warn"


def test_system_builds(tmp_path: Path) -> None:
    game = _game(tmp_path)
    assert _run(game, _config(tmp_path, wine_version="system"), _tools("wine"))["lutris-wine-ok"] == "ok"
    assert _run(game, _config(tmp_path, wine_version="system"))["lutris-wine-gone"] == "warn"
    assert _run(game, _config(tmp_path, wine_version="winehq-staging"))["lutris-wine-gone"] == "warn"
    _touch(tmp_path / "opt-staging" / "wine")
    assert _run(game, _config(tmp_path, wine_version="winehq-staging"))["lutris-wine-ok"] == "ok"
    _touch(tmp_path / "usr-lib" / "wine-9.0" / "bin" / "wine")
    assert _run(game, _config(tmp_path, wine_version="System wine-9.0"))["lutris-wine-ok"] == "ok"


# --- the prefix ------------------------------------------------------------------------


def test_prefix_states(tmp_path: Path) -> None:
    game = _game(tmp_path)
    assert _run(game, _config(tmp_path, prefix=""))["lutris-prefix-unset"] == "info"
    assert _run(game, _config(tmp_path, prefix=str(tmp_path / "new")))["lutris-prefix-none"] == "info"
    link = tmp_path / "link"
    link.symlink_to(tmp_path / "nowhere")
    assert _run(game, _config(tmp_path, prefix=str(link)))["lutris-prefix-broken-link"] == "error"
    assert _run(game, _config(tmp_path, prefix="relative/pfx"))["lutris-prefix-unchecked"] == "info"


def test_prefix_with_a_tilde(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    _touch(tmp_path / "Games" / "pfx" / "user.reg")
    assert _run(_game(tmp_path), _config(tmp_path, prefix="~/Games/pfx"))["lutris-prefix-ok"] == "ok"


# --- the command prefix -----------------------------------------------------------------


@pytest.mark.parametrize(("command", "tools", "expected"), [
    ("gamemoderun", ("gamemoderun",), ("lutris-prefix-command-ok", "ok")),
    ("strangle 60", (), ("lutris-prefix-command-missing", "error")),
    ("MANGOHUD=1 mangohud", ("mangohud",), ("lutris-prefix-command-env", "error")),
    ("gamemoderun 'unclosed", ("gamemoderun",), ("lutris-prefix-command-unreadable", "error")),
    ("$HOME/bin/wrap", (), ("lutris-prefix-command-unchecked", "info")),
    ("./wrap.sh", (), ("lutris-prefix-command-unchecked", "info")),
])
def test_prefix_command(tmp_path: Path, command: str, tools: tuple[str, ...], expected: tuple[str, str]) -> None:
    found = _run(_game(tmp_path), _config(tmp_path, prefix_command=command), _tools(*tools))
    assert expected in found.items()


def test_prefix_command_path_and_native_games(tmp_path: Path) -> None:
    wrapper = _touch(tmp_path / "bin" / "wrap", 0o755)
    game = _game(tmp_path, "linux")
    assert _run(game, _config(tmp_path, "linux", prefix_command=f"{wrapper} --x"))["lutris-prefix-command-ok"] == "ok"
    missing = _run(game, _config(tmp_path, "linux", prefix_command=f"{tmp_path}/bin/nope"))
    assert missing["lutris-prefix-command-missing"] == "error"
    assert not any(i.startswith("lutris-prefix-command") for i in _run(game, _config(tmp_path, "linux")))


def test_prefix_command_expands_variables(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WRAP_ARGS", "--fps 60")
    found = _run(_game(tmp_path), _config(tmp_path, prefix_command="strangle $WRAP_ARGS"), _tools("strangle"))
    assert found["lutris-prefix-command-ok"] == "ok"


# --- Flatpak Lutris ---------------------------------------------------------------------


def test_flatpak_could_not_check(tmp_path: Path) -> None:
    sandboxed = tmp_path / "sandboxed"
    install = _install(tmp_path, flatpak=True, umu=False)
    game = _game(tmp_path, directory=sandboxed / "game", install=install)
    cfg = _config(tmp_path, exe=str(sandboxed / "game" / "game.exe"), prefix_command="gamemoderun",
                  wine_version="system")
    found = _run(game, cfg, _tools("gamemoderun", "wine", "umu-run"))
    assert found["lutris-folder-unchecked"] == "info"
    assert found["lutris-exe-unchecked"] == "info"
    assert found["lutris-wine-unchecked"] == "info"
    assert found["lutris-prefix-command-unchecked"] == "info"
    # the default build: umu may be inside the sandbox
    assert _run(game, replace(cfg, wine_version=""))["lutris-umu-unchecked"] == "info"
    assert not [lvl for lvl in found.values() if lvl in ("error", "warn")]


def test_flatpak_paths_outside_the_sandbox_are_checked(tmp_path: Path) -> None:
    install = _install(tmp_path, flatpak=True)  # umu in its runtime folder, which the host sees
    game = _game(tmp_path, install=install)
    found = _run(game, _config(tmp_path, prefix_command=str(tmp_path / "bin" / "nope")))
    assert found["lutris-prefix-command-missing"] == "error"
    assert (found["lutris-exe-ok"], found["lutris-wine-ok"], found["lutris-folder-ok"]) == ("ok", "ok", "ok")


def test_flatpak_proton_in_steam_is_unchecked(tmp_path: Path) -> None:
    steamapps = tmp_path / "Steam" / "steamapps"
    _touch(steamapps / "common" / "Proton 9.0" / "proton")
    game = _game(tmp_path, install=_install(tmp_path, flatpak=True))
    found = _run(game, _config(tmp_path, wine_version="Proton 9.0"), proton_dirs=[steamapps])
    assert found["lutris-wine-unchecked"] == "info"


def test_no_game_install_known(tmp_path: Path) -> None:
    game = replace(_game(tmp_path), install=None)
    found = _run(game, _config(tmp_path, wine_version="lutris-7.2"))
    assert found["lutris-wine-unchecked"] == "info"


def test_all_texts_are_plain(tmp_path: Path) -> None:
    """No em or en dashes in anything a player reads."""
    game = _game(tmp_path, directory=tmp_path / "gone")
    cases = [
        _config(tmp_path, exe="", prefix="", prefix_command="X=1 y", arch="win32", wine_version="custom"),
        _config(tmp_path, exe="a.exe", prefix_command="$X", wine_version="lutris-7.2"),
        _config(tmp_path, prefix_command="'", wine_version="system"),
    ]
    texts = []
    for cfg in cases + [None, LutrisConfig(runner="wine", game_file_found=False)]:
        for f in check_lutris(game=game, config=cfg, tool_exists=_tools(), proton_dirs=[]):
            texts += [f["title"], f["detail"], f["fix"]]
    texts += [f["detail"] for f in check_lutris(game=replace(game, runner="dosbox"), config=None,
                                               tool_exists=_tools())]
    assert texts and not [t for t in texts if "\u2014" in t or "\u2013" in t]


# --- path_state: there, gone, cannot tell ------------------------------------------------------


def _ps(hidden: Path | None = None, gone: Path | None = None):  # type: ignore[no-untyped-def]
    def state(path: Path) -> bool | None:
        if hidden is not None and (path == hidden or hidden in path.parents):
            return None
        if gone is not None and (path == gone or gone in path.parents):
            return False
        return path.exists()
    return state


@pytest.mark.parametrize(("which", "expected"), [
    (None, "lutris-exe-ok"), ("gone", "lutris-exe-missing"), ("hidden", "lutris-exe-unchecked")])
def test_path_state_decides_the_program(tmp_path: Path, which: str | None, expected: str) -> None:
    game, config = _game(tmp_path), _config(tmp_path)
    exe = Path(config.exe)
    state = _ps(**({which: exe} if which else {}))
    levels = _levels(check_lutris(game=game, config=config, tool_exists=_tools("umu-run"), path_state=state))
    assert expected in levels
    if which == "hidden":
        assert "lutris-exe-missing" not in levels


@pytest.mark.parametrize(("which", "expected"), [
    (None, "lutris-folder-ok"), ("hidden", "lutris-folder-unchecked")])
def test_path_state_decides_the_folder(tmp_path: Path, which: str | None, expected: str) -> None:
    game, config = _game(tmp_path), _config(tmp_path, exe="/elsewhere/game.exe")
    folder = Path(game.directory)
    state = _ps(**({which: folder} if which else {}))
    levels = _levels(check_lutris(game=game, config=config, tool_exists=_tools("umu-run"), path_state=state))
    assert expected in levels and "lutris-folder-missing" not in levels


@pytest.mark.parametrize(("which", "expected"), [
    (None, "lutris-wine-ok"), ("gone", "lutris-wine-gone"), ("hidden", "lutris-wine-unchecked")])
def test_path_state_decides_a_system_build(tmp_path: Path, which: str | None, expected: str) -> None:
    build = lutris_check.SYSTEM_WINE_LIB / "wine-9" / "bin" / "wine"
    _touch(build, 0o755)
    game, config = _game(tmp_path), _config(tmp_path, wine_version="System wine-9")
    state = _ps(**({which: build} if which else {}))
    levels = _levels(check_lutris(game=game, config=config, tool_exists=_tools("umu-run"), path_state=state))
    assert expected in levels


def test_path_state_none_for_umu_is_could_not_check(tmp_path: Path) -> None:
    install = _install(tmp_path, umu=False)
    game, config = _game(tmp_path, install=install), _config(tmp_path)
    state = _ps(hidden=install.runtime_dir)
    levels = _levels(check_lutris(game=game, config=config, tool_exists=_tools(), path_state=state))
    assert "lutris-umu-unchecked" in levels and "lutris-umu-missing" not in levels
    levels = _levels(check_lutris(game=game, config=config, tool_exists=_tools()))
    assert "lutris-umu-missing" in levels


@pytest.mark.parametrize(("which", "expected"), [
    (None, "lutris-prefix-ok"), ("hidden", "lutris-prefix-unchecked")])
def test_path_state_decides_the_prefix(tmp_path: Path, which: str | None, expected: str) -> None:
    game, config = _game(tmp_path), _config(tmp_path)
    prefix = Path(config.prefix)
    state = _ps(**({which: prefix} if which else {}))
    levels = _levels(check_lutris(game=game, config=config, tool_exists=_tools("umu-run"), path_state=state))
    assert expected in levels
