"""Heroic per-game settings: read as Heroic would see them, and the launch writer.

Each test builds a Heroic config root under tmp_path and points
``heroic.HEROIC_ROOTS`` at it, as tests/test_library_sources.py does.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from protonshift.core import heroic
from protonshift.core.heroic_config import (
    HeroicWine,
    get_heroic_game_config,
    read_launch_settings,
    set_heroic_wine_version,
    write_launch_state,
)

APP = "game1"


def _write(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    r = tmp_path / "heroic"
    (r / "GamesConfig").mkdir(parents=True)
    monkeypatch.setattr(heroic, "HEROIC_ROOTS", [r])
    return r


def _global(root: Path, **settings: object) -> None:
    _write(root / "config.json", {"defaultSettings": settings, "version": "v0"})


def _game(root: Path, block: object, app: str = APP) -> Path:
    path = root / "GamesConfig" / f"{app}.json"
    _write(path, {app: block, "version": "v0", "explicit": True})
    return path


PROTON = {"bin": "/builds/ge/proton", "name": "GE", "type": "proton"}
WINE = {"bin": "/builds/w/bin/wine", "name": "W", "type": "wine", "wineserver": "/builds/w/bin/wineserver"}


# --- read_launch_settings: values over defaults ---------------------------------


def test_game_block_over_global_defaults(root: Path) -> None:
    _global(root, verboseLogs=False, useGameMode=True, showMangohud=True, wineVersion=WINE,
            enviromentOptions=[{"key": "GLOBAL", "value": "1"}])
    _game(root, {
        "enviromentOptions": [{"key": "DXVK_HUD", "value": "fps"}],
        "wrapperOptions": [{"exe": "gamemoderun", "args": ""}, {"exe": "/opt/w", "args": "-a 'b c'"}],
        "launcherArgs": "--skip",
        "wineVersion": PROTON,
        "verboseLogs": True,
        "targetExe": "/g/game.exe",
        "winePrefix": "~/prefixes/g",
        "unknownKey": [1, 2],
    })
    s = read_launch_settings(APP)
    assert s is not None
    assert s.exists is True
    assert s.env == (("DXVK_HUD", "fps"),)
    assert s.wrappers == (("gamemoderun", ""), ("/opt/w", "-a 'b c'"))
    assert s.launcher_args == "--skip"
    assert s.wine == HeroicWine("GE", "/builds/ge/proton", "proton")
    assert s.own_wine is True
    assert s.default_wine == HeroicWine("W", "/builds/w/bin/wine", "wine", wineserver="/builds/w/bin/wineserver")
    assert s.verbose_logs is True              # game's own value wins
    assert s.use_game_mode is True             # from the global defaults
    assert s.show_mangohud is True
    assert s.target_exe == "/g/game.exe"
    assert s.wine_prefix == str(Path.home()) + "/prefixes/g"


def test_missing_keys_read_as_global_defaults(root: Path) -> None:
    _global(root, verboseLogs=False, useGameMode=True, wineVersion=WINE)
    _game(root, {})
    s = read_launch_settings(APP)
    assert s is not None
    assert s.wine == s.default_wine
    assert s.own_wine is False
    assert (s.verbose_logs, s.use_game_mode, s.show_mangohud) == (False, True, False)
    assert (s.env, s.wrappers, s.launcher_args, s.target_exe) == ((), (), "", "")


def test_no_file_and_no_config_json_uses_heroic_built_in_defaults(root: Path) -> None:
    s = read_launch_settings(APP)
    assert s is not None
    assert s.exists is False
    assert s.wine is None and s.default_wine is None   # Heroic picks one at run time
    assert (s.verbose_logs, s.use_game_mode, s.show_mangohud) == (True, False, False)


def test_flatpak_heroic_defaults_to_game_mode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    r = tmp_path / ".var" / "app" / heroic.HEROIC_FLATPAK_ID / "config" / "heroic"
    (r / "GamesConfig").mkdir(parents=True)
    monkeypatch.setattr(heroic, "HEROIC_ROOTS", [r])
    s = read_launch_settings(APP)
    assert s is not None and s.use_game_mode is True


def test_file_without_the_game_key_is_an_empty_block(root: Path) -> None:
    _global(root, verboseLogs=False)
    _write(root / "GamesConfig" / f"{APP}.json", {"version": "v0"})
    s = read_launch_settings(APP)
    assert s is not None and s.exists is True and s.verbose_logs is False


def test_wrapper_without_args_reads_as_empty(root: Path) -> None:
    _game(root, {"wrapperOptions": [{"exe": "strace"}]})
    s = read_launch_settings(APP)
    assert s is not None and s.wrappers == (("strace", ""),)


def test_empty_wine_object_is_no_build(root: Path) -> None:
    _game(root, {"wineVersion": {}})
    s = read_launch_settings(APP)
    assert s is not None and s.wine is None and s.own_wine is True


# --- read_launch_settings: every None path --------------------------------------


def test_none_without_heroic(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(heroic, "HEROIC_ROOTS", [tmp_path / "absent"])
    assert read_launch_settings(APP) is None


@pytest.mark.parametrize("text", ["{ not json", "[1, 2]", '{"defaultSettings": []}', '{"version": "v0"}'])
def test_none_on_bad_config_json(root: Path, text: str) -> None:
    (root / "config.json").write_text(text, encoding="utf-8")
    _game(root, {})
    assert read_launch_settings(APP) is None


@pytest.mark.parametrize("text", ["{ not json", "[1]", json.dumps({APP: "oops"}), json.dumps({APP: [1]})])
def test_none_on_bad_game_file(root: Path, text: str) -> None:
    (root / "GamesConfig" / f"{APP}.json").write_text(text, encoding="utf-8")
    assert read_launch_settings(APP) is None


def test_none_on_unreadable_game_file(root: Path) -> None:
    (root / "GamesConfig" / f"{APP}.json").mkdir()  # exists, cannot be opened as a file
    assert read_launch_settings(APP) is None


@pytest.mark.parametrize("block", [
    {"enviromentOptions": "A=1"},
    {"enviromentOptions": [{"key": "A", "value": "1"}, "B=2"]},
    {"enviromentOptions": [{"key": "A"}]},
    {"enviromentOptions": [{"key": "A", "value": 1}]},
    {"wrapperOptions": {"exe": "x"}},
    {"wrapperOptions": [{"exe": "x", "args": ""}, {"args": "-a"}]},
    {"wrapperOptions": [{"exe": "x", "args": ["-a"]}]},
    {"launcherArgs": ["-a"]},
    {"wineVersion": "proton"},
    {"wineVersion": {"bin": "/p", "name": "P"}},
    {"wineVersion": {"bin": "/p", "name": "P", "type": "steam"}},
    {"wineVersion": {"bin": "/p", "name": "P", "type": "wine", "wineserver": 3}},
    {"verboseLogs": "yes"},
    {"useGameMode": 1},
    {"showMangohud": None},
    {"targetExe": 5},
    {"winePrefix": {}},
])
def test_none_on_wrong_shape(root: Path, block: dict) -> None:
    _game(root, block)
    assert read_launch_settings(APP) is None


def test_none_on_wrong_shape_in_global_defaults(root: Path) -> None:
    _global(root, wrapperOptions=[{"exe": 1}])
    _game(root, {})
    assert read_launch_settings(APP) is None


# --- get_heroic_game_config: the card shows effective values -------------------


def test_card_shows_global_default_for_missing_toggle(root: Path) -> None:
    _global(root, autoInstallVkd3d=True, enableEsync=False, useGameMode=True)
    _game(root, {"showMangohud": True, "wineVersion": PROTON})
    cfg = get_heroic_game_config(APP)
    assert cfg.exists is True
    assert cfg.auto_install_vkd3d is True    # was shown as off before
    assert cfg.enable_esync is False
    assert cfg.use_game_mode is True
    assert cfg.show_mangohud is True
    assert cfg.wine_version.name == "GE" and cfg.wine_version.wine_type == "proton"
    assert not hasattr(cfg, "other_options")


def test_card_without_game_file_shows_defaults(root: Path) -> None:
    _global(root, enableFsync=False, wineVersion=WINE)
    cfg = get_heroic_game_config(APP)
    assert cfg.exists is False
    assert cfg.enable_fsync is False
    assert cfg.wine_version.name == "W"


def test_card_with_broken_config_json_falls_back_to_built_in(root: Path) -> None:
    (root / "config.json").write_text("{ nope", encoding="utf-8")
    _game(root, {"enableEsync": False})
    cfg = get_heroic_game_config(APP)
    assert cfg.exists is True
    assert cfg.enable_esync is False and cfg.auto_install_dxvk is True


# --- write_launch_state ----------------------------------------------------------


def _read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_writer_merges_and_keeps_unknown_keys(root: Path) -> None:
    path = _game(root, {"winePrefix": "/p", "enableEsync": True, "unknownKey": {"a": 1},
                        "enviromentOptions": [{"key": "OLD", "value": "1"}]})
    assert write_launch_state(APP, env=[("DXVK_HUD", "fps"), ("WINEDLLOVERRIDES", "d3d9=n;dinput8=n,b")],
                              wrappers=[("gamemoderun", "")], launcher_args="--skip",
                              wine=HeroicWine("GE", "/builds/ge/proton", "proton"))
    data = _read(path)
    block = data[APP]
    assert block["winePrefix"] == "/p" and block["enableEsync"] is True
    assert block["unknownKey"] == {"a": 1}
    assert block["enviromentOptions"] == [{"key": "DXVK_HUD", "value": "fps"},
                                          {"key": "WINEDLLOVERRIDES", "value": "d3d9=n;dinput8=n,b"}]
    assert block["wrapperOptions"] == [{"exe": "gamemoderun", "args": ""}]
    assert block["launcherArgs"] == "--skip"
    assert block["wineVersion"] == PROTON
    assert data["version"] == "v0" and data["explicit"] is True


def test_writer_round_trips_what_the_reader_returns(root: Path) -> None:
    _game(root, {"enviromentOptions": [{"key": "A", "value": "x y"}],
                 "wrapperOptions": [{"exe": "/w", "args": "-a"}], "launcherArgs": "-b", "wineVersion": WINE})
    s = read_launch_settings(APP)
    assert s is not None
    assert write_launch_state(APP, env=s.env, wrappers=s.wrappers, launcher_args=s.launcher_args, wine=s.wine)
    assert read_launch_settings(APP) == s


def test_writer_removes_own_build(root: Path) -> None:
    _global(root, wineVersion=WINE)
    path = _game(root, {"wineVersion": PROTON, "other": 1})
    assert write_launch_state(APP, env=[], wrappers=[], launcher_args="", wine=None)
    assert "wineVersion" not in _read(path)[APP]
    assert _read(path)[APP]["other"] == 1
    s = read_launch_settings(APP)
    assert s is not None and s.own_wine is False and s.wine == s.default_wine


def test_writer_keeps_extra_fields_of_the_same_build(root: Path) -> None:
    stored = {**WINE, "lib": "/builds/w/lib", "extra": "kept"}
    path = _game(root, {"wineVersion": stored})
    assert write_launch_state(APP, env=[], wrappers=[], launcher_args="", wine=("W", WINE["bin"], "wine"))
    assert _read(path)[APP]["wineVersion"] == stored


def test_writer_accepts_a_plain_sequence_for_the_build(root: Path) -> None:
    path = _game(root, {})
    assert write_launch_state(APP, env=[], wrappers=[], launcher_args="",
                              wine=["W", "/w/bin/wine", "wine", "/w/bin/wineserver"])
    assert _read(path)[APP]["wineVersion"] == {"bin": "/w/bin/wine", "name": "W", "type": "wine",
                                               "wineserver": "/w/bin/wineserver"}


def test_writer_creates_a_missing_file(root: Path) -> None:
    assert write_launch_state(APP, env=[("A", "1")], wrappers=[], launcher_args="", wine=None)
    assert _read(root / "GamesConfig" / f"{APP}.json")[APP]["enviromentOptions"] == [{"key": "A", "value": "1"}]


def test_writer_reports_failure_without_heroic(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(heroic, "HEROIC_ROOTS", [tmp_path / "absent"])
    assert write_launch_state(APP, env=[], wrappers=[], launcher_args="", wine=None) is False


def test_writer_refuses_non_object_game_slot(root: Path) -> None:
    path = root / "GamesConfig" / f"{APP}.json"
    path.write_text(json.dumps({APP: "oops"}), encoding="utf-8")
    assert write_launch_state(APP, env=[], wrappers=[], launcher_args="", wine=None) is False
    assert _read(path) == {APP: "oops"}



# --- write_launch_state: only the parts named ---------------------------------------------------------


def test_write_only_the_named_parts(root: Path) -> None:
    path = _game(root, {"winePrefix": "/p", "launcherArgs": "-keep"})
    assert write_launch_state(APP, env=[("DXVK_ASYNC", "1")], wrappers=[("gamemoderun", "")],
                              launcher_args="-new", wine=None, parts=["env"])
    data = json.loads(path.read_text(encoding="utf-8"))[APP]
    assert data == {"winePrefix": "/p", "launcherArgs": "-keep",
                    "enviromentOptions": [{"key": "DXVK_ASYNC", "value": "1"}]}


def test_write_of_the_build_part_alone(root: Path) -> None:
    path = _game(root, {"wineVersion": PROTON, "launcherArgs": "-keep"})
    assert write_launch_state(APP, env=[], wrappers=[], launcher_args="", wine=None, parts=("wine",))
    assert json.loads(path.read_text(encoding="utf-8"))[APP] == {"launcherArgs": "-keep"}


def test_parts_unnamed_are_still_validated_before_writing(root: Path) -> None:
    path = _game(root, {"launcherArgs": "-keep"})
    before = path.read_text(encoding="utf-8")
    with pytest.raises(ValueError):
        write_launch_state(APP, env=[("1BAD", "x")], wrappers=[], launcher_args="", wine=None, parts=["wrappers"])
    with pytest.raises(ValueError):
        write_launch_state(APP, env=[], wrappers=[], launcher_args="", wine=None, parts=["environment"])
    assert path.read_text(encoding="utf-8") == before


# --- set_heroic_wine_version -------------------------------------------------------


def _wine_tree(base: Path, *, wineserver: bool = True, lib: bool = True, lib64: bool = True) -> Path:
    wine = base / "w" / "bin" / "wine"
    wine.parent.mkdir(parents=True)
    wine.write_text("", encoding="utf-8")
    if wineserver:
        (wine.parent / "wineserver").write_text("", encoding="utf-8")
    if lib:
        (base / "w" / "lib").mkdir()
    if lib64:
        (base / "w" / "lib64").mkdir()
    return wine


def test_choosing_a_wine_build_writes_what_heroic_writes(root: Path, tmp_path: Path) -> None:
    wine = _wine_tree(tmp_path)
    path = _game(root, {})
    assert set_heroic_wine_version(APP, "W", str(wine), "wine")
    assert _read(path)[APP]["wineVersion"] == {
        "bin": str(wine), "name": "W", "type": "wine", "wineserver": str(wine.parent / "wineserver"),
        "lib32": str(wine.parent.parent / "lib"), "lib": str(wine.parent.parent / "lib64"),
    }
    # and Heroic's own validity check, as ProtonShift reads it, passes
    build = read_launch_settings(APP).wine
    assert build is not None and build.wineserver


def test_choosing_a_wine_build_skips_what_is_not_there(root: Path, tmp_path: Path) -> None:
    wine = _wine_tree(tmp_path, wineserver=False, lib=False, lib64=False)
    path = _game(root, {})
    assert set_heroic_wine_version(APP, "W", str(wine), "wine")
    assert _read(path)[APP]["wineVersion"] == {"bin": str(wine), "name": "W", "type": "wine"}


def test_choosing_a_proton_build_writes_three_fields(root: Path, tmp_path: Path) -> None:
    program = tmp_path / "ge" / "proton"
    program.parent.mkdir()
    program.write_text("", encoding="utf-8")
    (program.parent / "wineserver").write_text("", encoding="utf-8")  # Heroic never records one for Proton
    path = _game(root, {})
    assert set_heroic_wine_version(APP, "GE", str(program), "proton")
    assert _read(path)[APP]["wineVersion"] == {"bin": str(program), "name": "GE", "type": "proton"}


@pytest.mark.parametrize(("name", "bin_path", "kind"), [
    ("W\nx", "/w/bin/wine", "wine"), ("W", "", "wine"), ("W", "/w/bin/wine", "bogus"),
])
def test_choosing_an_invalid_build_writes_nothing(root: Path, name: str, bin_path: str, kind: str) -> None:
    path = _game(root, {"wineVersion": PROTON})
    before = path.read_text(encoding="utf-8")
    assert set_heroic_wine_version(APP, name, bin_path, kind) is False
    assert path.read_text(encoding="utf-8") == before
