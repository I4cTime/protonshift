"""Tests for the non-Steam library sources and the Steam tool filter.

Each test builds the launcher's on-disk files in a temp dir and points the
module's root list at it - no real launcher needed.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
import vdf

from protonshift.core import heroic, lutris
from protonshift.core.steam import is_steam_tool
from protonshift.core.steam_shortcuts import read_shortcuts

# --- Steam tools ----------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    ["Proton Experimental", "Proton 9.0 (Beta)", "Proton 8.0", "Proton Hotfix", "Proton EasyAntiCheat Runtime",
     "Proton BattlEye Runtime", "Steam Linux Runtime 4.0", "Steam Linux Runtime 3.0 (sniper)",
     "Steam Linux Runtime 1.0 (scout)", "Steamworks Common Redistributables"],
)
def test_steam_tools_are_recognized(name: str) -> None:
    assert is_steam_tool(name)


@pytest.mark.parametrize("name", ["Manor Lords", "Protonium", "Proton Pulse", "Steam Marines", "Icarus"])
def test_games_are_not_tools(name: str) -> None:
    assert not is_steam_tool(name)


# --- Heroic -----------------------------------------------------------------------


def _write(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


@pytest.fixture
def heroic_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "heroic"
    root.mkdir()
    monkeypatch.setattr(heroic, "HEROIC_ROOTS", [root])
    return root


def test_heroic_amazon_and_sideload(heroic_root: Path, tmp_path: Path) -> None:
    _write(heroic_root / "nile_config" / "nile" / "installed.json",
           [{"id": "amzn1.adg.product.abc", "version": "1", "path": str(tmp_path / "Games" / "Some Amazon Game")},
            {"version": "no id, skipped"}, "garbage"])
    _write(heroic_root / "store_cache" / "nile_library.json",
           {"library": [{"app_name": "amzn1.adg.product.abc", "title": "Amazon Title"}]})
    _write(heroic_root / "GamesConfig" / "amzn1.adg.product.abc.json",
           {"amzn1.adg.product.abc": {"winePrefix": "/prefixes/amazon"}, "version": "v0"})
    _write(heroic_root / "sideload_apps" / "library.json", {"games": [
        {"app_name": "side1", "title": "Windows Sideload", "is_installed": True, "folder_name": "/games/win",
         "install": {"executable": "/games/win/game.exe", "platform": "Windows"}},
        {"app_name": "side2", "title": "Native Sideload", "is_installed": True,
         "install": {"executable": "/games/native/run.sh", "platform": "linux"}},
        {"app_name": "side3", "title": "Removed", "is_installed": False, "install": {}},
    ]})
    _write(heroic_root / "GamesConfig" / "side1.json", {"side1": {"winePrefix": "/prefixes/side1"}})
    _write(heroic_root / "GamesConfig" / "side2.json", {"side2": {"winePrefix": "/prefixes/default"}})

    games = {g.app_id: g for g in heroic.discover_heroic_games()}
    assert set(games) == {"amzn1.adg.product.abc", "side1", "side2"}

    amazon = games["amzn1.adg.product.abc"]
    assert (amazon.store, amazon.name, amazon.is_native) == ("amazon", "Amazon Title", False)
    assert amazon.prefix_path == Path("/prefixes/amazon")

    win = games["side1"]
    assert (win.store, win.platform, win.install_path) == ("sideload", "windows", Path("/games/win"))
    assert win.prefix_path == Path("/prefixes/side1")

    native = games["side2"]
    assert native.is_native
    assert native.prefix_path is None  # a native game has no prefix even if a default was written
    assert native.install_path == Path("/games/native")


def test_heroic_amazon_title_falls_back_to_folder(heroic_root: Path) -> None:
    _write(heroic_root / "nile_config" / "nile" / "installed.json", [{"id": "x1", "path": "/g/Folder Name"}])
    assert heroic.discover_heroic_games()[0].name == "Folder Name"


def test_heroic_corrupt_store_does_not_hide_others(heroic_root: Path) -> None:
    (heroic_root / "sideload_apps").mkdir()
    (heroic_root / "sideload_apps" / "library.json").write_text("{not json", encoding="utf-8")
    _write(heroic_root / "nile_config" / "nile" / "installed.json", [{"id": "x1", "path": "/g/a"}])
    assert [g.app_id for g in heroic.discover_heroic_games()] == ["x1"]


def test_heroic_gog_platform_from_installed_record(heroic_root: Path) -> None:
    # gog_store/installed.json: "platform" is "windows", "osx" or "linux".
    _write(heroic_root / "gog_store" / "installed.json", {"installed": [
        {"appName": "100", "platform": "linux", "install_path": "/g/native", "is_dlc": False},
        {"appName": "200", "platform": "windows", "install_path": "/g/win", "is_dlc": False},
        {"appName": "300", "platform": "osx", "install_path": "/g/mac", "is_dlc": False},
        {"appName": "400", "install_path": "/g/unknown", "is_dlc": False},
        {"appName": "500", "platform": "amiga", "install_path": "/g/odd", "is_dlc": False},
    ]})
    _write(heroic_root / "GamesConfig" / "100.json", {"100": {"winePrefix": "/prefixes/default"}})
    _write(heroic_root / "GamesConfig" / "200.json", {"200": {"winePrefix": "/prefixes/200"}})
    games = {g.app_id: g for g in heroic.discover_heroic_games()}
    assert games["100"].platform == "linux" and games["100"].is_native
    assert games["100"].prefix_path is None  # a native game has no prefix
    assert games["200"].platform == "windows" and games["200"].prefix_path == Path("/prefixes/200")
    assert games["300"].platform == "mac" and not games["300"].is_native
    assert games["400"].platform == "windows"  # no value: the default
    assert games["500"].platform == "windows"  # a value we cannot read: the default


def test_heroic_epic_platform_from_installed_record(heroic_root: Path) -> None:
    # legendary's installed.json: "platform" is Windows, Win32, Mac, Android or iOS.
    _write(heroic_root / "legendaryConfig" / "legendary" / "installed.json", {
        "Win": {"title": "A", "install_path": "/g/a", "platform": "Windows"},
        "W32": {"title": "B", "install_path": "/g/b", "platform": "Win32"},
        "Mac": {"title": "C", "install_path": "/g/c", "platform": "Mac"},
        "None": {"title": "D", "install_path": "/g/d"},
    })
    games = {g.app_id: g for g in heroic.discover_heroic_games()}
    assert games["Win"].platform == "windows"
    assert games["W32"].platform == "windows"
    assert games["Mac"].platform == "mac"
    assert games["None"].platform == "windows"
    assert not any(g.is_native for g in games.values())  # Heroic runs every Epic game through Wine here


def test_heroic_flatpak_root_is_recognised(tmp_path: Path) -> None:
    assert heroic.is_flatpak_root(tmp_path / ".var" / "app" / heroic.HEROIC_FLATPAK_ID / "config" / "heroic")
    assert not heroic.is_flatpak_root(tmp_path / ".config" / "heroic")


# --- Lutris -----------------------------------------------------------------------


def test_lutris_runner_and_service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "lutris"
    (root / "games").mkdir(parents=True)
    prefix = tmp_path / "prefix"
    prefix.mkdir()
    (root / "games" / "123-wine-game.yml").write_text(f"game:\n  prefix: {prefix}\n", encoding="utf-8")
    conn = sqlite3.connect(root / "pga.db")
    conn.execute("CREATE TABLE games (name TEXT, slug TEXT, directory TEXT, installed INTEGER, "
                 "runner TEXT, service TEXT)")
    conn.executemany("INSERT INTO games VALUES (?, ?, ?, ?, ?, ?)", [
        ("Wine Game", "wine-game", str(tmp_path), 1, "wine", "gog"),
        ("Native Game", "native-game", "", 1, "linux", None),
        ("Not Installed", "nope", "", 0, "wine", None),
    ])
    conn.commit()
    conn.close()
    monkeypatch.setattr(lutris, "LUTRIS_ROOTS", [root])

    games = {g.app_id: g for g in lutris.discover_lutris_games()}
    assert set(games) == {"wine-game", "native-game"}
    assert (games["wine-game"].runner, games["wine-game"].service) == ("wine", "gog")
    assert games["wine-game"].prefix_path == prefix
    assert not games["wine-game"].is_native
    assert games["native-game"].is_native
    assert games["native-game"].service == ""


def test_lutris_old_database_without_runner_columns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "lutris"
    root.mkdir()
    conn = sqlite3.connect(root / "pga.db")
    conn.execute("CREATE TABLE games (name TEXT, slug TEXT, directory TEXT, installed INTEGER)")
    conn.execute("INSERT INTO games VALUES ('Old', 'old', '', 1)")
    conn.commit()
    conn.close()
    monkeypatch.setattr(lutris, "LUTRIS_ROOTS", [root])
    game = lutris.discover_lutris_games()[0]
    assert (game.app_id, game.runner, game.service) == ("old", "", "")
    assert game.config_path is None  # no configpath column and no file named for the slug


def _lutris_db(root: Path, rows: list[tuple], *, configpath: bool = True) -> None:
    root.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(root / "pga.db")
    cols = "name TEXT, slug TEXT, directory TEXT, installed INTEGER, runner TEXT, service TEXT"
    conn.execute(f"CREATE TABLE games ({cols}{', configpath TEXT' if configpath else ''})")
    marks = ", ".join("?" * (7 if configpath else 6))
    conn.executemany(f"INSERT INTO games VALUES ({marks})", rows)
    conn.commit()
    conn.close()


@pytest.fixture
def lutris_roots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """A native data folder and the config folder Lutris prefers for it."""
    data, config = tmp_path / "share" / "lutris", tmp_path / "config" / "lutris"
    monkeypatch.setattr(lutris, "LUTRIS_ROOTS", [data])
    monkeypatch.setattr(lutris, "LUTRIS_CONFIG_DIRS", {data: config})
    monkeypatch.setattr(lutris, "FLATPAK_ROOTS", set())
    return data, config


def test_lutris_config_dir_follows_lutris(lutris_roots: tuple[Path, Path]) -> None:
    data, config = lutris_roots
    _lutris_db(data, [("Game", "game", "", 1, "wine", None, "game-1700000000")])
    # no config folder: Lutris uses the data folder
    game = lutris.discover_lutris_games()[0]
    assert game.install is not None and game.install.config_dir == data
    assert game.config_path == data / "games" / "game-1700000000.yml"
    # once ~/.config/lutris exists, it is the config folder
    config.mkdir(parents=True)
    game = lutris.discover_lutris_games()[0]
    assert game.install is not None and game.install.config_dir == config
    assert game.config_path == config / "games" / "game-1700000000.yml"
    assert not game.is_flatpak


def test_lutris_configpath_picks_the_file(lutris_roots: tuple[Path, Path], tmp_path: Path) -> None:
    data, _ = lutris_roots
    prefix = tmp_path / "prefix"
    prefix.mkdir()
    games = data / "games"
    games.mkdir(parents=True)
    (games / "game-1700000000.yml").write_text(f"game:\n  prefix: {prefix}\n", encoding="utf-8")
    # an older file for the same slug, which a slug match could have picked
    (games / "game-1600000000.yml").write_text("game:\n  prefix: /elsewhere\n", encoding="utf-8")
    _lutris_db(data, [
        ("Game", "game", str(tmp_path), 1, "wine", "gog", "game-1700000000"),
        ("Gone", "gone", str(tmp_path / "moved"), 1, "wine", None, "gone-1"),
        ("Odd", "odd", "", 1, "wine", None, "../escape"),
    ])
    games_found = {g.app_id: g for g in lutris.discover_lutris_games()}
    game = games_found["game"]
    assert game.config_path == games / "game-1700000000.yml"
    assert game.prefix_path == prefix
    assert (game.install_path, game.directory) == (tmp_path, str(tmp_path))
    gone = games_found["gone"]
    assert gone.config_path == games / "gone-1.yml" and not gone.config_path.exists()
    # a folder that is gone keeps its raw path for Diagnose; install_path still means "exists"
    assert (gone.install_path, gone.directory, gone.prefix_path) == (None, str(tmp_path / "moved"), None)
    assert games_found["odd"].config_path is None  # a configpath that would leave games/


def test_lutris_slug_fallback_needs_one_match(lutris_roots: tuple[Path, Path]) -> None:
    data, _ = lutris_roots
    games = data / "games"
    games.mkdir(parents=True)
    (games / "one-1700000000.yml").write_text("game:\n  exe: a\n", encoding="utf-8")
    (games / "two-1.yml").write_text("", encoding="utf-8")
    (games / "two-2.yml").write_text("", encoding="utf-8")
    (games / "one-more-3.yml").write_text("", encoding="utf-8")  # another game's slug, not a match
    _lutris_db(data, [("One", "one", "", 1, "wine", None, ""), ("Two", "two", "", 1, "wine", None, None)])
    found = {g.app_id: g.config_path for g in lutris.discover_lutris_games()}
    assert found == {"one": games / "one-1700000000.yml", "two": None}


def test_lutris_prefix_outside_the_reader_falls_back(lutris_roots: tuple[Path, Path], tmp_path: Path,
                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    data, _ = lutris_roots
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "pfx").mkdir()
    games = data / "games"
    games.mkdir(parents=True)
    (games / "a-1.yml").write_text("game:\n  prefix: ~/pfx\n", encoding="utf-8")
    # an anchor puts the file outside what the reader takes; the prefix tools still find the prefix
    (games / "b-1.yml").write_text(f"game: &g\n  prefix: {tmp_path / 'pfx'}\n", encoding="utf-8")
    _lutris_db(data, [("A", "a", "", 1, "wine", None, "a-1"), ("B", "b", "", 1, "wine", None, "b-1")])
    found = {g.app_id: g.prefix_path for g in lutris.discover_lutris_games()}
    assert found == {"a": tmp_path / "pfx", "b": tmp_path / "pfx"}


def test_lutris_flatpak_and_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    native = tmp_path / "share" / "lutris"
    flatpak = tmp_path / "var" / "data" / "lutris"
    flatpak_config = tmp_path / "var" / "config" / "lutris"
    flatpak_config.mkdir(parents=True)
    (flatpak_config / "lutris.conf").write_text(
        "[lutris]\nrunner_dir = /custom/runners\nauto_update_runtime = False\numu_path = /my/umu\n",
        encoding="utf-8")
    _lutris_db(flatpak, [("Game", "game", "", 1, "linux", None, "game-1")])
    monkeypatch.setattr(lutris, "LUTRIS_ROOTS", [native, flatpak])  # no native database: the Flatpak one is used
    monkeypatch.setattr(lutris, "LUTRIS_CONFIG_DIRS", {flatpak: flatpak_config})
    monkeypatch.setattr(lutris, "FLATPAK_ROOTS", {flatpak})
    game = lutris.discover_lutris_games()[0]
    assert game.is_flatpak and game.install is not None
    install = game.install
    assert install.config_dir == flatpak_config
    assert install.wine_dir == Path("/custom/runners/wine")
    assert install.runtime_dir == flatpak / "runtime"
    assert not install.runtime_updates
    # a Flatpak Lutris's own /usr is in its sandbox: only the custom path and the runtime folder count
    assert install.umu_candidates() == [Path("/my/umu/umu-run"), Path("/my/umu/umu_run.py"),
                                        flatpak / "runtime" / "umu" / "umu-run",
                                        flatpak / "runtime" / "umu" / "umu_run.py"]


def test_lutris_proton_search_dirs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    steam = tmp_path / "steam"
    (steam / "steamapps").mkdir(parents=True)
    (steam / "compatibilitytools.d").mkdir()
    (steam / "config").mkdir()
    library = tmp_path / "library"
    (library / "steamapps").mkdir(parents=True)
    unmounted = tmp_path / "unmounted"
    (unmounted / "steamapps").mkdir(parents=True)
    (steam / "config" / "libraryfolders.vdf").write_text(vdf.dumps({"libraryfolders": {
        "0": {"path": str(steam)},
        "1": {"path": str(library)},
        "2": {"path": str(unmounted), "mounted": "0"},
    }}), encoding="utf-8")
    extra = tmp_path / "extra"
    extra.mkdir()
    monkeypatch.setenv("STEAM_EXTRA_COMPAT_TOOLS_PATHS", f"{extra}:{tmp_path / 'absent'}")
    monkeypatch.setattr(lutris, "STEAM_DATA_DIRS", (str(tmp_path / "nosteam"), str(steam)))
    assert lutris.proton_search_dirs() == [
        extra, steam / "steamapps", steam / "compatibilitytools.d", library / "steamapps",
    ]
    (steam / "config" / "libraryfolders.vdf").write_text('"libraryfolders"\n{\n"0" {', encoding="utf-8")
    assert lutris.proton_search_dirs() is None  # a library list that can't be read: can't call a build gone


# --- Steam non-Steam shortcuts ------------------------------------------------------


def test_read_shortcuts(tmp_path: Path) -> None:
    steam_root = tmp_path / "Steam"
    start_dir = tmp_path / "games" / "tool"
    start_dir.mkdir(parents=True)
    signed_id = -1234567890  # Steam stores the id as a signed 32-bit int
    unsigned = signed_id & 0xFFFFFFFF
    (steam_root / "steamapps" / "compatdata" / str(unsigned)).mkdir(parents=True)
    path = tmp_path / "shortcuts.vdf"
    path.write_bytes(vdf.binary_dumps({"shortcuts": {
        "0": {"appid": signed_id, "AppName": "My Game", "Exe": f'"{start_dir}/game.exe"',
              "StartDir": f'"{start_dir}"', "LaunchOptions": "-windowed"},
        "1": {"appid": 42, "appname": "Lowercase Keys", "exe": "/x/y", "StartDir": "/does/not/exist"},
        "2": {"AppName": "No id, skipped"},
    }}))

    shortcuts = {s.name: s for s in read_shortcuts(path, steam_root)}
    assert set(shortcuts) == {"My Game", "Lowercase Keys"}

    game = shortcuts["My Game"]
    assert game.app_id == str(unsigned)
    assert game.game_id == str((unsigned << 32) | 0x02000000)
    assert game.exe == f"{start_dir}/game.exe"
    assert game.start_dir == start_dir
    assert game.launch_options == "-windowed"
    assert game.compatdata_path == steam_root / "steamapps" / "compatdata" / str(unsigned)

    other = shortcuts["Lowercase Keys"]
    assert (other.app_id, other.start_dir, other.compatdata_path) == ("42", None, None)


def test_read_shortcuts_missing_or_corrupt(tmp_path: Path) -> None:
    assert read_shortcuts(tmp_path / "absent.vdf", tmp_path) == []
    bad = tmp_path / "bad.vdf"
    bad.write_bytes(b"\x00\x01garbage")
    assert read_shortcuts(bad, tmp_path) == []


# --- system Proton builds seen from inside a Flatpak --------------------------------


def test_system_compat_dirs_in_flatpak_use_the_host_mount(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from protonshift.core import steam

    host = tmp_path / "run-host"
    tools = host / "usr" / "share" / "steam" / "compatibilitytools.d"
    (tools / "proton-ge-custom").mkdir(parents=True)
    monkeypatch.setattr(steam, "FLATPAK_HOST_ROOT", host)
    monkeypatch.setattr(steam, "SYSTEM_COMPAT_DIRS", (Path("/usr/share/steam/compatibilitytools.d"),))
    monkeypatch.setenv("XDG_DATA_DIRS", "")

    # outside a sandbox the host mount is not consulted
    monkeypatch.setattr(steam, "in_flatpak", lambda: False)
    assert tools not in steam.get_system_compattools_dirs()

    monkeypatch.setattr(steam, "in_flatpak", lambda: True)
    assert tools in steam.get_system_compattools_dirs()
    # shown to the user as the path they know, without the sandbox prefix
    assert steam.host_display_path(tools / "proton-ge-custom") == (
        "/usr/share/steam/compatibilitytools.d/proton-ge-custom"
    )


def test_host_display_path_leaves_other_paths_alone() -> None:
    from protonshift.core.steam import host_display_path

    assert host_display_path("/home/u/.steam/root/compatibilitytools.d/GE") == "/home/u/.steam/root/compatibilitytools.d/GE"
    assert host_display_path("/run/hostile/x") == "/run/hostile/x"
    assert host_display_path("/run/host") == "/"


# --- Lutris folders inside ProtonShift's own Flatpak ---------------------------------


def test_lutris_xdg_variables_count_only_outside_our_sandbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Inside our Flatpak these point at ProtonShift's own ~/.var/app folders, not at the user's Lutris.
    default = tmp_path / "default"
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "ours"))
    monkeypatch.setattr(lutris, "in_flatpak", lambda: False)
    assert lutris._xdg("XDG_DATA_HOME", default) == tmp_path / "ours"
    monkeypatch.setattr(lutris, "in_flatpak", lambda: True)
    assert lutris._xdg("XDG_DATA_HOME", default) == default
