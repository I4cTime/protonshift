"""Security / file-safety regression tests for protonshift.core.

Pure-core tests: no Qt imports, everything runs against tmp_path.
Covers the audit fixes: app_id path traversal (shader cache), bash-key
injection (ScopeBuddy), tolerant decoding, fail-closed JSON writes
(Heroic, user fixes), VDF Apps/apps merge, backup filename uniqueness, and
fix pack rules that cannot carry shell text into launch options.
"""

from __future__ import annotations

import json
import shlex
from datetime import UTC, datetime
from pathlib import Path

import pytest
import vdf

from protonshift.core import fixes as fixes_mod
from protonshift.core import heroic_config, saves
from protonshift.core import paths as paths_mod
from protonshift.core.fix_apply import plan
from protonshift.core.fix_pack import Action, PackError, parse_rule
from protonshift.core.mangohud import read_mangohud_config
from protonshift.core.prefix import delete_prefix
from protonshift.core.scopebuddy import parse_scb_conf, write_scb_conf
from protonshift.core.shader_cache import clear_shader_cache, get_shader_cache_info
from protonshift.core.snapshots import GameState
from protonshift.core.steam import get_userdata_dir
from protonshift.core.vdf_config import read_launch_options, set_launch_options

# --------------------------------------------------------------------------- #
# 1 - shader cache: app_id validation + containment
# --------------------------------------------------------------------------- #

@pytest.fixture
def steam_root(tmp_path: Path) -> Path:
    root = tmp_path / "steam"
    cache = root / "steamapps" / "shadercache" / "12345"
    cache.mkdir(parents=True)
    (cache / "blob.bin").write_bytes(b"x" * 64)
    return root


def test_shader_cache_valid_app_id(steam_root: Path) -> None:
    info = get_shader_cache_info(steam_root, "12345")
    assert info.exists
    assert info.size_bytes == 64
    assert clear_shader_cache(steam_root, "12345")
    assert not (steam_root / "steamapps" / "shadercache" / "12345").exists()


@pytest.mark.parametrize("bad_id", ["..", "../..", "12345/../..", "", "abc", "12 34", "1;rm"])
def test_shader_cache_rejects_bad_app_id(steam_root: Path, bad_id: str) -> None:
    info = get_shader_cache_info(steam_root, bad_id)
    assert not info.exists
    assert clear_shader_cache(steam_root, bad_id) is False
    # the critical bit: steamapps itself must survive
    assert (steam_root / "steamapps").exists()
    assert (steam_root / "steamapps" / "shadercache" / "12345").exists()


def test_shader_cache_rejects_symlink_escape(steam_root: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "victim.txt").write_text("keep me")
    link = steam_root / "steamapps" / "shadercache" / "666"
    link.symlink_to(outside)
    assert clear_shader_cache(steam_root, "666") is False
    assert (outside / "victim.txt").exists()


# --------------------------------------------------------------------------- #
# 2 - ScopeBuddy: key injection rejected, valid round-trip
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize(
    "bad_key",
    ["$(reboot)", "X; rm -rf ~", "KEY WITH SPACE", "1LEADING_DIGIT", "", "a-b", "PATH\n"],
)
def test_write_scb_conf_rejects_bad_keys(tmp_path: Path, bad_key: str) -> None:
    conf = tmp_path / "scb.conf"
    with pytest.raises(ValueError):
        write_scb_conf(conf, {bad_key: "1"})
    assert not conf.exists()  # nothing written


def test_scb_conf_round_trip(tmp_path: Path) -> None:
    conf = tmp_path / "scb.conf"
    cfg = {
        "SCB_GAMESCOPE_ARGS": "-W 3840 -H 2160 -f -b",
        "SCB_AUTO_HDR": "1",
        "SCB_DEBUG": "",
        "MY_VAR": "value with 'quotes' and #hash",
    }
    assert write_scb_conf(conf, cfg)
    assert parse_scb_conf(conf) == cfg


def test_write_scb_conf_preserves_comments_and_bash(tmp_path: Path) -> None:
    conf = tmp_path / "scb.conf"
    conf.write_text(
        "# keep this comment\n"
        "if [ -n \"$X\" ]; then\n"
        "  INNER=1\n"
        "fi\n"
        "SCB_AUTO_VRR=0\n",
        encoding="utf-8",
    )
    assert write_scb_conf(conf, {"SCB_AUTO_VRR": "1"})
    text = conf.read_text(encoding="utf-8")
    assert "# keep this comment" in text
    assert "INNER=1" in text
    assert "SCB_AUTO_VRR=1" in text


# --------------------------------------------------------------------------- #
# 3 - non-UTF-8 bytes must not raise
# --------------------------------------------------------------------------- #

def test_parse_scb_conf_bad_bytes(tmp_path: Path) -> None:
    conf = tmp_path / "scb.conf"
    conf.write_bytes(b"SCB_DEBUG=1\n\xff\xfe garbage\nSCB_AUTO_RES=0\n")
    parsed = parse_scb_conf(conf)
    assert parsed["SCB_DEBUG"] == "1"
    assert parsed["SCB_AUTO_RES"] == "0"


def test_write_scb_conf_over_bad_bytes(tmp_path: Path) -> None:
    conf = tmp_path / "scb.conf"
    conf.write_bytes(b"# \xff comment\nSCB_DEBUG=0\n")
    assert write_scb_conf(conf, {"SCB_DEBUG": "1"})
    assert parse_scb_conf(conf)["SCB_DEBUG"] == "1"


def test_read_mangohud_config_bad_bytes(tmp_path: Path) -> None:
    conf = tmp_path / "MangoHud.conf"
    conf.write_bytes(b"fps\n\xffbroken=\xfe\nfont_size=24\n")
    parsed = read_mangohud_config(conf)
    assert parsed["fps"] == ""
    assert parsed["font_size"] == "24"


# --------------------------------------------------------------------------- #
# 4 - Heroic config: fail closed on corrupt JSON, guard non-dict slots
# --------------------------------------------------------------------------- #

@pytest.fixture
def heroic_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    cfg_dir = tmp_path / "GamesConfig"
    cfg_dir.mkdir()
    monkeypatch.setattr(heroic_config, "_get_games_config_dir", lambda: cfg_dir)
    return cfg_dir


def _launch_state(app_id: str = "game1", **over: object) -> bool:
    args: dict = {"env": [("DXVK_HUD", "fps")], "wrappers": [("gamemoderun", "")],
                  "launcher_args": "--skip", "wine": None}
    args.update(over)
    return heroic_config.write_launch_state(app_id, **args)


def test_heroic_write_refuses_corrupt_file(heroic_dir: Path) -> None:
    cfg_file = heroic_dir / "game1.json"
    cfg_file.write_text("{ not json !!", encoding="utf-8")
    assert _launch_state() is False
    assert cfg_file.read_text(encoding="utf-8") == "{ not json !!"  # untouched


def test_heroic_write_refuses_non_dict_top_level(heroic_dir: Path) -> None:
    cfg_file = heroic_dir / "game1.json"
    cfg_file.write_text("[1, 2, 3]", encoding="utf-8")
    assert _launch_state() is False
    assert cfg_file.read_text(encoding="utf-8") == "[1, 2, 3]"


def test_heroic_write_preserves_other_settings(heroic_dir: Path) -> None:
    cfg_file = heroic_dir / "game1.json"
    cfg_file.write_text(
        json.dumps({"game1": {"winePrefix": "/p", "enableEsync": True}, "version": "v0"}),
        encoding="utf-8",
    )
    assert _launch_state()
    data = json.loads(cfg_file.read_text(encoding="utf-8"))
    assert data["game1"]["winePrefix"] == "/p"
    assert data["game1"]["enableEsync"] is True
    assert data["game1"]["enviromentOptions"] == [{"key": "DXVK_HUD", "value": "fps"}]
    assert data["version"] == "v0"


# The Heroic launch writer is a boundary like scb.conf's key check: environment
# names and wrapper programs decide what runs when the game starts, so a bad
# value is refused before a byte is written.
@pytest.mark.parametrize("over", [
    {"env": [("1BAD", "x")]},
    {"env": [("BAD-NAME", "x")]},
    {"env": [("A B", "x")]},
    {"env": [("", "x")]},
    {"env": [("LD_PRELOAD;rm", "x")]},
    {"env": [("A", "1"), ("A", "2")]},
    {"env": [("A", "x\ny")]},
    {"env": [("A", "x\x00y")]},
    {"env": [("A", "x\ry")]},
    {"env": [("A", "x\u2028y")]},
    {"env": [("A", "x\x1by")]},
    {"env": [("A", 5)]},
    {"wrappers": [("gamemoderun\n", "")]},
    {"wrappers": [("strace", "-f\x00")]},
    {"wrappers": [("strace", "a\tb")]},
    {"launcher_args": "--a\n--b"},
    {"wine": ("GE", "/p/proton\n", "proton")},
    {"wine": ("GE", "/p/proton", "shell")},
    {"wine": ("GE", "", "proton")},
    {"wine": ("GE", "/p/proton")},
    {"wine": {"name": "GE", "bin": "/p", "type": "proton"}},
    {"wine": ("GE\x7f", "/p/proton", "proton")},
])
def test_heroic_launch_writer_rejects_before_writing(heroic_dir: Path, over: dict) -> None:
    cfg_file = heroic_dir / "game1.json"
    before = json.dumps({"game1": {"launcherArgs": "keep"}, "version": "v0"})
    cfg_file.write_text(before, encoding="utf-8")
    with pytest.raises(ValueError):
        _launch_state(**over)
    assert cfg_file.read_text(encoding="utf-8") == before


def test_heroic_launch_writer_rejects_without_creating_a_file(heroic_dir: Path) -> None:
    with pytest.raises(ValueError):
        _launch_state("game2", env=[("1BAD", "x")])
    assert not (heroic_dir / "game2.json").exists()


def test_heroic_read_non_dict_app_slot(heroic_dir: Path) -> None:
    (heroic_dir / "game1.json").write_text(json.dumps({"game1": "oops"}), encoding="utf-8")
    cfg = heroic_config.get_heroic_game_config("game1")
    assert cfg.exists is False  # no AttributeError, treated as unreadable


# --------------------------------------------------------------------------- #
# 5 - user fixes: fail closed on corrupt JSON
# --------------------------------------------------------------------------- #

def test_add_user_fix_refuses_corrupt_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fixes_mod, "_USER_FIXES_DIR", tmp_path)
    corrupt = tmp_path / "123.json"
    corrupt.write_text("[ broken", encoding="utf-8")
    assert fixes_mod.add_user_fix("123", "t", "d", "env", "K", "V") is False
    assert corrupt.read_text(encoding="utf-8") == "[ broken"  # untouched


def test_add_user_fix_appends(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fixes_mod, "_USER_FIXES_DIR", tmp_path)
    assert fixes_mod.add_user_fix("123", "first", "d", "env", "A", "1")
    assert fixes_mod.add_user_fix("123", "second", "d", "env", "B", "2")
    saved = json.loads((tmp_path / "123.json").read_text(encoding="utf-8"))
    assert [f["title"] for f in saved] == ["first", "second"]


# --------------------------------------------------------------------------- #
# 6 - VDF: "Apps" merged into "apps", not dropped
# --------------------------------------------------------------------------- #

def test_vdf_both_casings_merged(tmp_path: Path) -> None:
    cfg = tmp_path / "localconfig.vdf"
    data = {
        "UserLocalConfigStore": {
            "Software": {
                "Valve": {
                    "Steam": {
                        "apps": {"111": {"LaunchOptions": "keep-lower"}},
                        "Apps": {
                            "222": {"LaunchOptions": "keep-upper"},
                            "111": {"LaunchOptions": "loser-on-collision"},
                        },
                    }
                }
            }
        }
    }
    with open(cfg, "w", encoding="utf-8") as f:
        vdf.dump(data, f, pretty=True)

    assert set_launch_options(cfg, "333", "new-opts")

    ok, opts = read_launch_options(cfg, "222")
    assert ok and opts == "keep-upper"  # previously discarded wholesale
    ok, opts = read_launch_options(cfg, "111")
    assert ok and opts == "keep-lower"  # lowercase wins on collision
    ok, opts = read_launch_options(cfg, "333")
    assert ok and opts == "new-opts"


# --------------------------------------------------------------------------- #
# 7 - userdata dir: deterministic multi-account pick
# --------------------------------------------------------------------------- #

def test_get_userdata_dir_prefers_recent_localconfig(tmp_path: Path) -> None:
    import os

    userdata = tmp_path / "userdata"
    for sid, mtime in (("100", 1000), ("200", 2000), ("300", 1500)):
        cfg = userdata / sid / "config"
        cfg.mkdir(parents=True)
        lc = cfg / "localconfig.vdf"
        lc.write_text("", encoding="utf-8")
        os.utime(lc, (mtime, mtime))
    picked = get_userdata_dir(tmp_path)
    assert picked is not None and picked.name == "200"


def test_get_userdata_dir_fallback_highest_id(tmp_path: Path) -> None:
    userdata = tmp_path / "userdata"
    for sid in ("5", "42", "7"):
        (userdata / sid).mkdir(parents=True)
    picked = get_userdata_dir(tmp_path)
    assert picked is not None and picked.name == "42"


# --------------------------------------------------------------------------- #
# 8 - backup filename uniqueness
# --------------------------------------------------------------------------- #

class _FrozenDatetime:
    """Stand-in for saves.datetime with a constant now()."""

    _FIXED = datetime(2026, 7, 22, 12, 0, 0, 123456, tzinfo=UTC)

    @classmethod
    def now(cls, tz=None):
        return cls._FIXED

    fromtimestamp = datetime.fromtimestamp


def test_backup_same_instant_gets_unique_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(saves, "_BACKUP_ROOT", tmp_path / "backups")
    monkeypatch.setattr(saves, "datetime", _FrozenDatetime)

    save_dir = tmp_path / "SavedGames"
    save_dir.mkdir()
    (save_dir / "slot1.sav").write_bytes(b"data")

    first = saves.backup_saves("123", [str(save_dir)])
    second = saves.backup_saves("123", [str(save_dir)])
    assert first is not None and second is not None
    assert first != second
    assert Path(first).exists() and Path(second).exists()


# --------------------------------------------------------------------------- #
# prefix deletion: only real prefixes, never a permitted root
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("marker", ["pfx", "drive_c"])
def test_delete_prefix_removes_real_prefix(tmp_path: Path, marker: str) -> None:
    prefix = tmp_path / "compatdata" / "12345"
    (prefix / marker).mkdir(parents=True)
    assert delete_prefix(str(prefix)) is True
    assert not prefix.exists()


def test_delete_prefix_removes_wine_prefix_by_registry(tmp_path: Path) -> None:
    prefix = tmp_path / "wine"
    prefix.mkdir()
    (prefix / "system.reg").write_text("WINE REGISTRY Version 2\n")
    assert delete_prefix(str(prefix)) is True


def test_delete_prefix_refuses_plain_folder(tmp_path: Path) -> None:
    # e.g. a Lutris prefix: pointed at ~/Games
    games = tmp_path / "Games"
    (games / "SomeGame").mkdir(parents=True)
    assert delete_prefix(str(games)) is False
    assert (games / "SomeGame").is_dir()


def test_delete_prefix_refuses_permitted_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    (home / "drive_c").mkdir(parents=True)
    monkeypatch.setattr(paths_mod, "_USER_PATH_ROOTS", (home,))
    assert delete_prefix(str(home)) is False
    assert home.is_dir()


# --------------------------------------------------------------------------- #
# fix pack: a rule cannot smuggle shell text into launch options
# --------------------------------------------------------------------------- #

def _pack_rule(*actions: dict) -> dict:
    return {
        "id": "smuggle-test",
        "title": "t",
        "cause": "c",
        "severity": "blocking",
        "match": {"log": [r"wine: could not load kernel32\.dll"]},
        "actions": list(actions),
        "source": "https://github.com/example/example/issues/1",
        "verified": "2026-11-16",
    }


def test_fix_pack_safe_rule_parses() -> None:
    parsed = parse_rule(_pack_rule(
        {"type": "env", "key": "PROTON_ENABLE_NVAPI", "value": "1"},
        {"type": "game_arg", "value": "-vulkan"},
        {"type": "remove_word", "value": "gamemoderun"},
    ))
    assert len(parsed.actions) == 3


@pytest.mark.parametrize(
    "value",
    ["1 2", "1;reboot", "$(reboot)", "`reboot`", "'1'", '"1"', "1\nreboot", "1\rreboot", "1&&x", "1|x", "%command%"],
)
def test_fix_pack_env_value_rejects_shell_text(value: str) -> None:
    with pytest.raises(PackError):
        parse_rule(_pack_rule({"type": "env", "key": "DXVK_HUD", "value": value}))


@pytest.mark.parametrize("value", ["vulkan", "%command%", "-a b", "-vulkan;reboot", "-x$(id)", "-a\n"])
def test_fix_pack_game_arg_must_be_one_switch(value: str) -> None:
    with pytest.raises(PackError):
        parse_rule(_pack_rule({"type": "game_arg", "value": value}))


@pytest.mark.parametrize("value", ["/usr/bin/gamemoderun", "../gamemoderun", "game moderun", "a;b", "%command%"])
def test_fix_pack_remove_word_rejects_paths_and_spaces(value: str) -> None:
    with pytest.raises(PackError):
        parse_rule(_pack_rule({"type": "remove_word", "value": value}))


@pytest.mark.parametrize(
    "key",
    ["LD_PRELOAD", "PATH", "STEAM_COMPAT_DATA_PATH", "LD_LIBRARY_PATH", "WINEDLLPATH", "LD_AUDIT",
     "PROTON_REMOTE_DEBUG_CMD", "SDL_DYNAMIC_API", "WINEDLLOVERRIDES"],
)
@pytest.mark.parametrize("kind", ["env", "unset_env"])
def test_fix_pack_rejects_loader_variables(kind: str, key: str) -> None:
    action = {"type": kind, "key": key}
    if kind == "env":
        action["value"] = "/tmp/x"
    with pytest.raises(PackError):
        parse_rule(_pack_rule(action))


def test_fix_pack_rejects_user_snippet_action() -> None:
    with pytest.raises(PackError):
        parse_rule(_pack_rule({"type": "user_snippet", "value": "reboot; %command%"}))


# A list of forbidden names is never complete, so a rule may only set
# variables in the families that tune Proton, Wine, the drivers and the overlay.
@pytest.mark.parametrize(
    "key",
    ["BASH_ENV", "GCONV_PATH", "VK_ICD_FILENAMES", "VK_ADD_LAYER_PATH", "LD_AUDIT", "SDL_DYNAMIC_API",
     "PROTON_REMOTE_DEBUG_CMD", "WINEDLLOVERRIDES"],
)
def test_fix_pack_env_outside_the_families_or_forbidden_is_rejected(key: str) -> None:
    with pytest.raises(PackError):
        parse_rule(_pack_rule({"type": "env", "key": key, "value": "1"}))
    # plan() refuses the same action when it is not the user's own
    assert plan([Action("env", key=key, value="1")], GameState("%command%", "")).blocked


@pytest.mark.parametrize("key", ["PROTON_LOG", "WINE_CPU_TOPOLOGY", "DXVK_HUD", "MANGOHUD"])
def test_fix_pack_env_in_the_families_is_accepted(key: str) -> None:
    (action,) = parse_rule(_pack_rule({"type": "env", "key": key, "value": "1"})).actions
    assert action == Action("env", key=key, value="1")


def _heroic_rule(match: dict, *actions: dict) -> dict:
    raw = _pack_rule(*actions)
    raw["match"] = match
    return raw


# On a plain Wine build a PROTON_ variable does nothing; a Heroic rule that
# sets one must be limited to Proton builds, or it offers a fix that changes
# nothing.
@pytest.mark.parametrize("when", [None, {"runner": ["wine"]}, {"runner": ["proton", "wine"]}])
def test_fix_pack_heroic_proton_variable_needs_proton_runner(when: dict | None) -> None:
    match: dict = {"launchers": ["steam", "heroic"], "log": [r"wine: could not load kernel32\.dll"]}
    if when is not None:
        match["when"] = when
    with pytest.raises(PackError, match="runner"):
        parse_rule(_heroic_rule(match, {"type": "env", "key": "PROTON_ENABLE_NVAPI", "value": "1"}))
    match["when"] = {"runner": ["proton"]}
    parsed = parse_rule(_heroic_rule(match, {"type": "env", "key": "PROTON_ENABLE_NVAPI", "value": "1"}))
    assert parsed.when.runner == ("proton",)


# A GOG id can be the same number as a Steam App ID and mean another game, so
# a per-game rule must never reach a Heroic game.
@pytest.mark.parametrize("launchers", [["heroic"], ["steam", "heroic"]])
def test_fix_pack_app_ids_never_reach_heroic(launchers: list) -> None:
    raw = _heroic_rule(
        {"launchers": launchers, "app_ids": ["1091500"], "log": [r"wine: could not load kernel32\.dll"]},
        {"type": "env", "key": "WINE_CPU_TOPOLOGY", "value": "4:0,1,2,3"},
    )
    with pytest.raises(PackError, match="app_ids"):
        parse_rule(raw)


def test_engine_logging_row_still_plans() -> None:
    change = plan([Action("env", "PROTON_LOG", "1")], GameState("", ""))
    assert change.blocked == "" and change.after.launch_options == "PROTON_LOG=1 %command%"


# --------------------------------------------------------------------------- #
# user fixes: any value, written so the shell takes it as one word
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize(
    "value",
    ["x; rm -rf ~", "$(id)", "`id`", "a b", "x && reboot", "a|b > /tmp/x", "$HOME", '"q"', "\\ ;"],
)
@pytest.mark.parametrize("start", ["", "gamemoderun %command% -novid", "KEY='old value' %command%"])
def test_user_env_value_is_one_shell_word(value: str, start: str) -> None:
    change = plan([Action("env", key="KEY", value=value)], GameState(start, ""), user=True)
    assert change.blocked == "", change.blocked
    line = change.after.launch_options
    words = shlex.split(line)
    # Exactly one assignment of KEY, holding the value untouched, and nothing
    # else in front of the game: no extra command, no extra word.
    before = words[: words.index("%command%")]
    assert before[0] == f"KEY={value}"
    assert [w for w in before if w.startswith("KEY=")] == [f"KEY={value}"]
    assert before[1:] == (["gamemoderun"] if start.startswith("gamemoderun") else [])
    # A second apply changes nothing.
    assert not plan([Action("env", key="KEY", value=value)], change.after, user=True).changed


@pytest.mark.parametrize("value", ["it's", "a\nreboot", "a\x00b", "x %command% y"])
def test_user_env_value_that_quoting_cannot_hold_is_refused(value: str) -> None:
    change = plan([Action("env", key="KEY", value=value)], GameState("%command%", ""), user=True)
    assert change.blocked
    assert change.after.launch_options == "%command%"


# --------------------------------------------------------------------------- #
# Heroic snapshot ids: the id becomes a file name, like the shader cache's app id
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("bad_id", ["..", "a/b", ".hidden", "", "a" * 129, "a\x00b", "../../etc/passwd"])
def test_heroic_snapshot_rejects_bad_id(bad_id: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from protonshift.core import snapshots
    from protonshift.core.snapshots import HeroicState

    monkeypatch.setenv("HOME", str(tmp_path))
    state = HeroicState((), (), "", None)
    assert not snapshots.heroic_id_ok(bad_id)
    with pytest.raises(ValueError):
        snapshots.record_heroic(bad_id, "label", "finding", state, HeroicState((), (), "-x", None))
    assert snapshots.heroic_history(bad_id) == []
    # nothing was created anywhere under the home folder
    assert not (tmp_path / ".config").exists()


# --------------------------------------------------------------------------- #
# Downloaded fix packs: the new boundaries (docs/fix-pack.md, "Distribution")
# --------------------------------------------------------------------------- #

def _source_rule(source: str) -> dict:
    return {**_pack_rule(), "source": source}


@pytest.mark.parametrize(
    "source",
    [
        "https://example.org/x",
        "https://github.com.evil.org/x",
        "https://evil.org/github.com/x",
        "https://www.github.com/x",
        "https://raw.githubusercontent.com/x/y",
        "https://github.com@evil.org/x",
        "https://evil.org@github.com/x",
        "https://user:pw@github.com/x",
        "https://github.com:8443/x",
        "http://github.com/x",
    ],
)
def test_fix_pack_source_must_be_on_the_host_list(source: str) -> None:
    with pytest.raises(PackError):
        parse_rule(_source_rule(source))


@pytest.mark.parametrize("field", ["title", "cause"])
@pytest.mark.parametrize("text", ["go to https://evil.org", "http://evil.org", "WWW.evil.org", "HtTpS://x"])
def test_fix_pack_text_carries_no_web_address(field: str, text: str) -> None:
    with pytest.raises(PackError):
        parse_rule({**_pack_rule(), field: text})
    with pytest.raises(PackError):
        parse_rule(_pack_rule({"type": "manual", "text": text}))


@pytest.fixture
def pack_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path))
    return tmp_path


def _published(revision: str, **rule_over: object) -> bytes:
    rule = {**_pack_rule(), "id": "published-rule", **rule_over}
    return json.dumps({"format": "protonshift-fix-pack", "version": 2, "revision": revision,
                       "rules": [rule]}).encode("utf-8")


def test_a_download_is_never_redirected(pack_home: Path) -> None:
    import http.server
    import threading

    from protonshift.core import fix_pack_updates

    class Redirect(http.server.BaseHTTPRequestHandler):
        hits: list[str] = []

        def log_message(self, *_a: object) -> None:
            pass

        def do_GET(self) -> None:  # noqa: N802
            type(self).hits.append(self.path)
            self.send_response(301)
            self.send_header("Location", "/elsewhere")
            self.send_header("Content-Length", "0")
            self.end_headers()

    httpd = http.server.HTTPServer(("127.0.0.1", 0), Redirect)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        with pytest.raises(fix_pack_updates.FetchError):
            fix_pack_updates._open(f"http://127.0.0.1:{httpd.server_address[1]}/pack", 5.0)
    finally:
        httpd.shutdown()
        httpd.server_close()
    assert Redirect.hits == ["/pack"]


def test_an_oversize_pack_is_refused_and_never_stored(pack_home: Path) -> None:
    from protonshift.core import fix_pack, fix_pack_updates

    body = _published("2030.01.1") + b" " * fix_pack.MAX_PACK_BYTES
    result = fix_pack_updates.check(fetch=lambda: body, now=10.0)
    assert result.outcome == "refused"
    assert not (fix_pack_updates.store_dir() / "pack.json").exists()


def _revisions() -> dict[str, str]:
    """Older, equal and higher revisions, all built from the bundled one."""
    from protonshift.core import fix_pack

    bundled = fix_pack.load_bundled_pack().revision
    year, month, _ = fix_pack.revision_key(bundled)
    return {"equal": bundled, "older-year": f"{year - 1}.12.9", "older-month-high-n": f"{year - 1}.{month:02d}.99"}


@pytest.mark.parametrize("kind", ["equal", "older-year", "older-month-high-n"])
def test_only_a_higher_revision_is_taken(pack_home: Path, kind: str) -> None:
    from protonshift.core import fix_pack_updates

    result = fix_pack_updates.check(fetch=lambda: _published(_revisions()[kind]), now=10.0)
    assert result.outcome == "current"
    assert fix_pack_updates.active_pack().origin == "bundled"
    assert not (fix_pack_updates.store_dir() / "pack.json").exists()


@pytest.mark.parametrize("number", ["12345", "9" * 5000])
def test_a_revision_number_is_bounded_to_four_digits(pack_home: Path, number: str) -> None:
    from protonshift.core import fix_pack, fix_pack_updates

    revision = f"{fix_pack.revision_key(fix_pack.load_bundled_pack().revision)[0] + 1}.01.{number}"
    with pytest.raises(fix_pack.PackError):
        fix_pack.revision_key(revision)
    result = fix_pack_updates.check(fetch=lambda: _published(revision), now=10.0)
    assert result.outcome == "refused"
    assert (fix_pack_updates.store_dir() / "state.json").is_file()
    assert fix_pack_updates.active_pack().origin == "bundled"


def test_the_revision_that_was_left_is_not_taken_by_an_automatic_check(pack_home: Path) -> None:
    from protonshift.core import fix_pack, fix_pack_updates

    year = fix_pack.revision_key(fix_pack.load_bundled_pack().revision)[0]
    body = _published(f"{year + 1}.01.1")
    assert fix_pack_updates.check(fetch=lambda: body, now=10.0).outcome == "updated"
    assert fix_pack_updates.reset() is True
    assert fix_pack_updates.check(fetch=lambda: body, now=20.0, automatic=True).outcome == "current"
    assert fix_pack_updates.active_pack().origin == "bundled"
    # "Check now" takes the revision that was left
    assert fix_pack_updates.check(fetch=lambda: body, now=30.0).outcome == "updated"


@pytest.mark.parametrize("text", [
    "www\u200b.example.org", "ww\u00adw.example.org", "https\u200b://example.org", "ht\u2060tps://example.org",
    "\uff57\uff57\uff57.example.org", "\uff48\uff54\uff54\uff50\uff53://example.org",
])
def test_a_disguised_web_address_is_refused_in_pack_text(text: str) -> None:
    with pytest.raises(PackError):
        parse_rule({**_pack_rule(), "title": text})
    with pytest.raises(PackError):
        parse_rule({**_pack_rule(), "cause": text})
    with pytest.raises(PackError):
        parse_rule(_pack_rule({"type": "manual", "text": text}))


def test_a_pack_with_a_forbidden_rule_does_not_become_the_only_rules(pack_home: Path) -> None:
    from protonshift.core import fix_pack_updates

    body = _published("2030.01.1", actions=[{"type": "env", "key": "LD_PRELOAD", "value": "x"}])
    assert fix_pack_updates.check(fetch=lambda: body, now=10.0).outcome == "refused"
    assert fix_pack_updates.active_pack().origin == "bundled"


def test_a_stored_pack_that_was_tampered_with_is_not_used(pack_home: Path) -> None:
    from protonshift.core import fix_pack_updates

    body = _published("2030.01.1")
    assert fix_pack_updates.check(fetch=lambda: body, now=10.0).outcome == "updated"
    path = fix_pack_updates.store_dir() / "pack.json"
    assert fix_pack_updates.active_pack().origin == "downloaded"
    path.write_bytes(body.replace(b"https://github.com/example/example/issues/1", b"https://evil.org/x"))
    assert fix_pack_updates.active_pack().origin == "bundled"
    # a rule that was made to carry shell text after the download
    path.write_bytes(_published("2030.01.1", actions=[{"type": "env", "key": "PROTON_X", "value": "1;reboot"}]))
    assert fix_pack_updates.active_pack().origin == "bundled"


def test_a_symlinked_stored_pack_is_not_used(pack_home: Path, tmp_path: Path) -> None:
    from protonshift.core import fix_pack_updates

    outside = tmp_path / "outside.json"
    outside.write_bytes(_published("2030.01.1"))
    base = fix_pack_updates.store_dir()
    base.mkdir(parents=True)
    (base / "pack.json").symlink_to(outside)
    assert fix_pack_updates.active_pack().origin == "bundled"
