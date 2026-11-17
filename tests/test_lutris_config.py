"""Tests for the Lutris YAML reader and the three-level merge."""

from __future__ import annotations

from pathlib import Path

import pytest

from protonshift.core.lutris import LutrisGame, LutrisInstall
from protonshift.core.lutris_config import (
    LutrisConfig,
    merge_levels,
    merged_config,
    parse_yaml,
    read_yaml_file,
)

# --- the subset it reads ---------------------------------------------------------


def test_nested_mappings_and_scalars() -> None:
    text = (
        "game:\n"
        "  exe: /games/Some Game/game.exe\n"
        "  args: '-windowed -nolauncher'\n"
        "  prefix: \"/home/u/.wine prefixes/game\"\n"
        "  arch: win64\n"
        "  empty:\n"
        "  quoted_empty: ''\n"
        "wine:\n"
        "  version: lutris-GE-Proton8-26-x86_64\n"
        "  dxvk: true\n"
        "  esync: False\n"
        "  fps: 60\n"
        "  scale: 1.5\n"
        "  nothing: null\n"
        "  tilde: ~\n"
        "  num_as_text: '60'\n"
    )
    assert parse_yaml(text) == {
        "game": {"exe": "/games/Some Game/game.exe", "args": "-windowed -nolauncher",
                 "prefix": "/home/u/.wine prefixes/game", "arch": "win64", "empty": None, "quoted_empty": ""},
        "wine": {"version": "lutris-GE-Proton8-26-x86_64", "dxvk": True, "esync": False, "fps": 60,
                 "scale": 1.5, "nothing": None, "tilde": None, "num_as_text": "60"},
    }


def test_quoting_and_escapes() -> None:
    text = (
        "a: 'it''s here'\n"
        "b: \"tab\\there \\\"q\\\" \\\\ \\xFC \\u65E5 \\U0001F600\"\n"
        "c: C:\\games\\x.exe\n"
        "d: value # a comment\n"
        "e: a#b\n"
        "f: 'a: b'\n"
        "'quoted key': 1\n"
        "\"dq key\": 2\n"
    )
    assert parse_yaml(text) == {
        "a": "it's here", "b": "tab\there \"q\" \\ \u00fc \u65e5 \U0001F600", "c": "C:\\games\\x.exe",
        "d": "value", "e": "a#b", "f": "a: b", "quoted key": 1, "dq key": 2,
    }


def test_folded_scalars() -> None:
    # PyYAML folds long strings over lines at its 80 column width.
    text = (
        "game:\n"
        "  exe: /home/u/Games/A Long Name/drive_c/Program Files (x86)/Publisher\n"
        "    Name/Game/game.exe\n"
        "  args: \"one\\\n"
        "    \\ two\"\n"
        "  text: 'first\n"
        "\n"
        "    second'\n"
        "  next: x\n"
    )
    assert parse_yaml(text) == {"game": {
        "exe": "/home/u/Games/A Long Name/drive_c/Program Files (x86)/Publisher Name/Game/game.exe",
        "args": "one two", "text": "first\nsecond", "next": "x",
    }}


def test_lists_comments_markers_and_empty_collections() -> None:
    text = (
        "---\n"
        "# Lutris writes no comments, but a person might\n"
        "system:\n"
        "  env: {}\n"
        "  include_processes: []\n"
        "  list:\n"
        "  - a\n"
        "  - b: 1\n"
        "    c: 2\n"
        "  -\n"
        "  - - nested\n"
        "  indented:\n"
        "    - x\n"
        "  after: kept\n"
        "...\n"
    )
    assert parse_yaml(text) == {"system": {
        "env": {}, "include_processes": [], "list": ["a", {"b": 1, "c": 2}, None, ["nested"]],
        "indented": ["x"], "after": "kept",
    }}


def test_empty_documents_are_empty_mappings() -> None:
    assert parse_yaml("") == {}
    assert parse_yaml("# only a comment\n\n") == {}
    assert parse_yaml("---\n") == {}
    assert parse_yaml("\ufeffa: 1\r\nb: 2\r\n") == {"a": 1, "b": 2}


@pytest.mark.parametrize("text", [
    "a: &anchor 1\nb: *anchor\n",      # anchors and aliases
    "a: *alias\n",
    "a: !!str 1\n",                    # tags
    "a: |\n  block\n",                 # block scalars
    "a: >\n  folded\n",
    "a: {b: 1}\n",                     # flow collections other than {} and []
    "a: [1, 2]\n",
    "a:\n\tb: 1\n",                    # tab indentation
    "a: 1\n  b: 2\n",                  # bad indentation
    "a:\n    b: 1\n  c: 2\n",
    "a: 1\n---\nb: 2\n",               # a second document
    "a: 'unterminated\n",
    "a: \"bad \\q escape\"\n",
    "a: 2020-01-01\n",                 # timestamps, octal, hex, sexagesimal
    "a: 0755\n",
    "a: 0x1F\n",
    "a: 1:20\n",
    "<<: {}\n",                        # merge keys
    "- a\n- b\n",                      # not a mapping
    "just text\n",
    "? complex\n: key\n",
    "a: b: c\n",                       # ': ' inside a plain value
    "%YAML 1.1\n---\na: 1\n",          # directives
    "a: 'x' trailing\n",
    "a: \x01\n",                       # control characters
    "a: x\tb\n",                       # tabs outside quotes
    "...\n",
])
def test_outside_the_subset_is_none(text: str) -> None:
    assert parse_yaml(text) is None


def test_read_yaml_file(tmp_path: Path) -> None:
    assert read_yaml_file(tmp_path / "absent.yml") == {}  # Lutris reads a missing file as empty
    bad = tmp_path / "bad.yml"
    bad.write_bytes(b"a: \xff\xfe\n")
    assert read_yaml_file(bad) is None
    good = tmp_path / "good.yml"
    good.write_text("a: 1\n", encoding="utf-8")
    assert read_yaml_file(good) == {"a": 1}


# --- PyYAML round trip -------------------------------------------------------------

_LUTRIS_SHAPED = [
    {
        "game": {"exe": "/home/u/Games/the-witcher-3/drive_c/GOG Games/The Witcher 3 Wild Hunt GOTY/bin/x64/"
                        "witcher3.exe",
                 "prefix": "/home/u/Games/the-witcher-3", "args": "-net -debugscripts", "arch": "win64",
                 "working_dir": ""},
        "wine": {"version": "wine-ge-8-26-x86_64", "dxvk": True, "esync": True, "custom_wine_path": None},
        "system": {"env": {"DXVK_HUD": "fps", "PROTON_LOG": "1", "WINEDLLOVERRIDES": "d3d11=n,b"},
                   "prefix_command": "gamemoderun", "gamemode": False, "mangohud": True,
                   "include_processes": "", "exclude_processes": "launcher.exe crashreporter.exe"},
    },
    {
        "game": {"exe": "/home/u/Games/Some Game With A Very Long Name That Will Need Folding/start.sh",
                 "args": "--fullscreen --skip-intro 'quoted part' \"double\" #notacomment"},
        "linux": {},
        "system": {"prefix_command": "strangle 60", "env": {}},
    },
    {
        "wine": {"version": "custom", "custom_wine_path": "/opt/wine builds/wine-9.0/bin/wine",
                 "Desktop": False, "WineDesktop": None, "overrides": {"d3dcompiler_47": "native,builtin"}},
        "system": {"disable_runtime": True, "env": {"LANG": "ja_JP.UTF-8", "TITLE": "Sp\u00eel: \u65e5\u672c"},
                   "gamescope": True, "gamescope_flags": "-f --adaptive-sync"},
    },
    {
        "game": {"exe": "  leading and trailing spaces  ", "prefix": "~/Games/prefix",
                 "args": "yes", "launch_configs": [{"name": "Editor", "exe": "editor.exe", "args": ""},
                                                   {"name": "Server", "exe": "server.exe"}]},
        "wine": {"version": "8.0", "esync": "on", "dll": "0755", "when": "2020-01-01"},
        "system": {"prefix_command": "MANGOHUD=1 env \\\nfoo", "env": {"PATH": "/a:/b", "EMPTY": ""}},
    },
]


@pytest.mark.parametrize("doc", _LUTRIS_SHAPED)
def test_round_trip_through_pyyaml(doc: dict) -> None:
    yaml = pytest.importorskip("yaml")
    # util/yaml.py write_yaml_to_file
    text = yaml.safe_dump(doc, default_flow_style=False)
    assert parse_yaml(text) == doc == yaml.safe_load(text)


# --- the merge ---------------------------------------------------------------------


def test_three_levels_merge_as_lutris_does() -> None:
    system = {"system": {"prefix_command": "system-cmd", "gamemode": True,
                         "env": {"A": "system", "B": "system", "C": "system"}}}
    runner = {"wine": {"version": "lutris-7.2", "custom_wine_path": "/runner/wine"},
              "system": {"env": {"B": "runner"}, "mangohud": True}}
    game = {"game": {"exe": "game.exe", "prefix": "~/pfx", "working_dir": "/w", "arch": "win32"},
            "wine": {"custom_wine_path": "/game/wine"},
            "system": {"prefix_command": "game-cmd", "env": {"C": "game", "": "dropped", "N": 1}}}
    cfg = merge_levels("wine", system, runner, game)
    assert cfg == LutrisConfig(
        runner="wine", exe="game.exe", working_dir="/w", prefix="~/pfx", arch="win32",
        wine_version="lutris-7.2", custom_wine_path="/game/wine", prefix_command="game-cmd",
        env={"A": "system", "B": "runner", "C": "game", "N": "1"},
    )


def test_env_replaced_when_the_lower_level_has_none() -> None:
    cfg = merge_levels("wine", {"system": {}}, {}, {"system": {"env": {"X": "1"}}})
    assert cfg is not None and cfg.env == {"X": "1"}


def test_wine_version_order() -> None:
    # read_version_from_config: game level, then runner level, skipping empty and ge-proton
    def version(runner_level: dict, game_level: dict) -> str:
        cfg = merge_levels("wine", {}, runner_level, game_level)
        assert cfg is not None
        return cfg.wine_version

    assert version({"wine": {"version": "runner-v"}}, {"wine": {"version": "game-v"}}) == "game-v"
    assert version({"wine": {"version": "runner-v"}}, {"wine": {"version": "ge-proton"}}) == "runner-v"
    assert version({"wine": {"version": "runner-v"}}, {"wine": {"version": ""}}) == "runner-v"
    assert version({"wine": {"version": "ge-proton"}}, {}) == ""
    assert version({"wine": None}, {"wine": None}) == ""


def test_native_game_ignores_the_wine_sections() -> None:
    cfg = merge_levels("linux", {}, {"wine": {"version": "x"}}, {"game": {"exe": "run.sh"}, "linux": {}})
    assert cfg is not None and (cfg.exe, cfg.wine_version) == ("run.sh", "")


@pytest.mark.parametrize("game", [
    {"game": "not a mapping"},
    {"system": ["a"]},
    {"system": {"env": "A=1"}},
])
def test_merge_refuses_shapes_lutris_cannot_use(game: dict) -> None:
    assert merge_levels("wine", {}, {}, game) is None


def test_merge_refuses_empty_env_over_an_existing_one() -> None:
    # merge_to_system_config would call dict.update(None) here
    assert merge_levels("wine", {"system": {"env": {"A": "1"}}}, {}, {"system": {"env": None}}) is None


def _install(tmp_path: Path) -> LutrisInstall:
    config = tmp_path / "config"
    (config / "games").mkdir(parents=True)
    (config / "runners").mkdir()
    return LutrisInstall(data_dir=tmp_path / "data", config_dir=config)


def test_merged_config_reads_the_three_files(tmp_path: Path) -> None:
    install = _install(tmp_path)
    (install.config_dir / "system.yml").write_text("system:\n  env:\n    A: '1'\n", encoding="utf-8")
    (install.config_dir / "runners" / "wine.yml").write_text("wine:\n  version: lutris-7.2\n", encoding="utf-8")
    game_file = install.games_dir / "game-1700000000.yml"
    game_file.write_text("game:\n  exe: /g/game.exe\nsystem:\n  env:\n    B: '2'\n", encoding="utf-8")
    game = LutrisGame("game", "Game", None, None, runner="wine", config_path=game_file, install=install)
    cfg = merged_config(game)
    assert cfg is not None
    assert (cfg.exe, cfg.wine_version, cfg.env, cfg.game_file_found) == (
        "/g/game.exe", "lutris-7.2", {"A": "1", "B": "2"}, True,
    )


def test_merged_config_missing_and_unreadable_files(tmp_path: Path) -> None:
    install = _install(tmp_path)
    game_file = install.games_dir / "gone-1.yml"
    game = LutrisGame("gone", "Gone", None, None, runner="wine", config_path=game_file, install=install)
    cfg = merged_config(game)  # no file at any level: Lutris reads them all as empty
    assert cfg is not None and not cfg.game_file_found and cfg.exe == ""

    (install.config_dir / "runners" / "wine.yml").write_text("wine: &a\n  version: x\n", encoding="utf-8")
    assert merged_config(game) is None  # a level that exists but can't be read with certainty

    no_path = LutrisGame("x", "X", None, None, runner="wine", config_path=None, install=install)
    assert merged_config(no_path) is None
    no_install = LutrisGame("x", "X", None, None, runner="wine", config_path=game_file)
    assert merged_config(no_install) is None
