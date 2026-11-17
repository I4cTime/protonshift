"""Apply and Undo for a Heroic game: planning (pure), display rows, and the disk path.

The disk tests write a real Heroic settings file under tmp_path through
``heroic_config.write_launch_state``; HOME points at tmp_path so snapshots
stay there too.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from protonshift.core import fix_apply, heroic, snapshots
from protonshift.core.fix_apply import (
    Change,
    apply_heroic,
    display_rows,
    plan,
    plan_for,
    plan_heroic,
    undo_latest_heroic,
)
from protonshift.core.fix_pack import Action
from protonshift.core.heroic_config import HeroicWine
from protonshift.core.snapshots import GameState, HeroicState

GE = HeroicWine("GE-Proton9-20", "/builds/ge/proton", "proton")
STATE = HeroicState(env=(("DXVK_HUD", "fps"),), wrappers=(("/usr/bin/gamemoderun", ""), ("mangohud", "")),
                    launcher_args="-skipintro", wine=GE)


def state(**over: Any) -> HeroicState:
    fields = {"env": STATE.env, "wrappers": STATE.wrappers, "launcher_args": STATE.launcher_args, "wine": STATE.wine}
    fields.update(over)
    return HeroicState(**fields)


# --- planning ---------------------------------------------------------------------------------------


def test_env_sets_or_replaces_one_entry() -> None:
    change = plan_heroic([Action("env", key="DXVK_ASYNC", value="1")], STATE)
    assert change.after.env == (("DXVK_HUD", "fps"), ("DXVK_ASYNC", "1")) and not change.blocked
    change = plan_heroic([Action("env", key="DXVK_HUD", value="full")], STATE)
    assert change.after.env == (("DXVK_HUD", "full"),)


def test_unset_env_removes_it() -> None:
    assert plan_heroic([Action("unset_env", key="DXVK_HUD")], STATE).after.env == ()


def test_game_arg_is_added_once() -> None:
    assert plan_heroic([Action("game_arg", value="-dx11")], STATE).after.launcher_args == "-skipintro -dx11"
    assert plan_heroic([Action("game_arg", value="-dx11")], state(launcher_args="")).after.launcher_args == "-dx11"
    already = plan_heroic([Action("game_arg", value="-skipintro")], STATE)
    assert not already.changed and not already.blocked


def test_game_arg_on_args_that_cannot_be_split_is_blocked() -> None:
    change = plan_heroic([Action("game_arg", value="-dx11")], state(launcher_args="-name 'open"))
    assert change.blocked and not change.changed


def test_remove_word_removes_every_wrapper_with_that_command_name() -> None:
    twice = state(wrappers=(("/usr/bin/gamemoderun", ""), ("gamemoderun", "-x"), ("mangohud", "")))
    assert plan_heroic([Action("remove_word", value="gamemoderun")], twice).after.wrappers == (("mangohud", ""),)


def test_default_proton_removes_the_games_own_build() -> None:
    assert plan_heroic([Action("default_proton")], STATE).after.wine is None
    assert not plan_heroic([Action("default_proton")], state(wine=None)).changed


def test_manual_changes_nothing_and_is_listed() -> None:
    change = plan_heroic([Action("manual", text="Verify the game files.")], STATE)
    assert not change.changed and change.manual == ("Verify the game files.",)


@pytest.mark.parametrize("kind", ["single_command", "add_command", "user_snippet"])
def test_steam_only_actions_are_blocked(kind: str) -> None:
    change = plan_heroic([Action(kind, value="-x")], STATE)
    assert change.blocked and change.after == STATE


@pytest.mark.parametrize("action", [
    Action("env", key="LD_PRELOAD", value="x"),
    Action("env", key="HOME", value="x"),  # outside the families a fix may set
    Action("unset_env", key="STEAM_COMPAT_DATA_PATH"),
    Action("env", key="DXVK_HUD", value="a b"),
    Action("env", key="DXVK_HUD", value="a\nb"),
    Action("game_arg", value="-a -b"),
    Action("remove_word", value="/usr/bin/gamemoderun"),
])
def test_pack_limits_hold_for_heroic(action: Action) -> None:
    change = plan_heroic([action], STATE)
    assert change.blocked and change.after == STATE


def test_a_list_naming_a_variable_twice_blocks_env_actions() -> None:
    twice = state(env=(("A", "1"), ("A", "2")))
    assert plan_heroic([Action("env", key="DXVK_HUD", value="1")], twice).blocked
    assert not plan_heroic([Action("default_proton")], twice).blocked


def test_plan_for_dispatches_on_the_state() -> None:
    steam = GameState("%command%", "")
    assert plan_for([Action("game_arg", value="-dx11")], steam) == plan([Action("game_arg", value="-dx11")], steam)
    assert plan_for([Action("game_arg", value="-dx11")], STATE).after.launcher_args == "-skipintro -dx11"
    assert plan_for([Action("env", key="X", value="1")], STATE, user=True).blocked


# --- display rows -----------------------------------------------------------------------------------


def test_heroic_rows_show_only_what_changes() -> None:
    change = plan_heroic([Action("env", key="DXVK_ASYNC", value="1"), Action("remove_word", value="gamemoderun"),
                          Action("default_proton")], STATE)
    assert change.rows == (
        ("Environment", "DXVK_HUD=fps", "DXVK_HUD=fps  DXVK_ASYNC=1"),
        ("Wrappers", "/usr/bin/gamemoderun  mangohud", "mangohud"),
        ("Wine or Proton build", "GE-Proton9-20", "Heroic's default"),
    )
    # A missing-wrapper fix shows the wrappers only.
    assert plan_heroic([Action("remove_word", value="mangohud")], STATE).rows == (
        ("Wrappers", "/usr/bin/gamemoderun  mangohud", "/usr/bin/gamemoderun"),
    )
    assert plan_heroic([Action("game_arg", value="-dx11")], STATE).rows == (
        ("Game arguments", "-skipintro", "-skipintro -dx11"),
    )
    # A plan that changes nothing has no rows.
    assert plan_heroic([Action("manual", text="Verify the game files.")], STATE).rows == ()
    empty = HeroicState((), (), "", None)
    assert display_rows(empty, empty) == ()


def test_steam_rows_show_only_what_changes() -> None:
    change = plan([Action("default_proton")], GameState("gamemoderun %command%", "GE-Proton9-20"))
    assert change.rows == (("Proton build", "GE-Proton9-20", "Steam's default"),)
    change = plan([Action("remove_word", value="gamemoderun")], GameState("gamemoderun %command%", ""))
    assert change.rows == (("Launch options", "gamemoderun %command%", change.after.launch_options),)
    assert len(change.rows) == 1
    assert plan([Action("manual", text="Do it.")], GameState("%command%", "")).rows == ()


# --- disk -------------------------------------------------------------------------------------------


APP = "Fancy"


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    r = tmp_path / "heroic"
    (r / "GamesConfig").mkdir(parents=True)
    monkeypatch.setattr(heroic, "HEROIC_ROOTS", [r])
    monkeypatch.setenv("HOME", str(tmp_path))
    return r


def write_game(root: Path, block: dict[str, Any], app: str = APP) -> Path:
    path = root / "GamesConfig" / f"{app}.json"
    path.write_text(json.dumps({app: block, "version": "v0", "explicit": True}), encoding="utf-8")
    return path


GAME = {
    "enviromentOptions": [{"key": "DXVK_HUD", "value": "fps"}],
    "wrapperOptions": [{"exe": "gamemoderun", "args": ""}],
    "launcherArgs": "-skipintro",
    "wineVersion": {"bin": "/builds/ge/proton", "name": "GE-Proton9-20", "type": "proton", "extra": "kept"},
    "winePrefix": "/prefixes/fancy",
}


def current() -> HeroicState:
    s = fix_apply.read_heroic_state(APP)
    assert s is not None
    return s


def test_apply_then_undo(root: Path) -> None:
    path = write_game(root, GAME)
    change = plan_heroic([Action("env", key="DXVK_ASYNC", value="1"), Action("remove_word", value="gamemoderun"),
                          Action("default_proton")], current())
    result = apply_heroic(APP, change, label="A fix", finding_id="f")
    assert result.ok and result.snapshot_id and result.state == change.after
    data = json.loads(path.read_text(encoding="utf-8"))[APP]
    assert data["enviromentOptions"][-1] == {"key": "DXVK_ASYNC", "value": "1"}
    assert data["wrapperOptions"] == [] and "wineVersion" not in data
    assert data["winePrefix"] == "/prefixes/fancy"  # every other key is kept
    assert snapshots.heroic_latest(APP).before == change.before

    undone = undo_latest_heroic(APP)
    assert undone.ok and current() == change.before
    data = json.loads(path.read_text(encoding="utf-8"))[APP]
    assert data["wineVersion"]["name"] == "GE-Proton9-20"
    assert snapshots.heroic_latest(APP) is None


def test_apply_refuses_a_plan_from_older_settings(root: Path) -> None:
    write_game(root, GAME)
    change = plan_heroic([Action("env", key="DXVK_ASYNC", value="1")], current())
    write_game(root, {**GAME, "launcherArgs": "-other"})
    result = apply_heroic(APP, change, label="A fix", finding_id="f")
    assert not result.ok and result.conflict and result.snapshot_id == ""
    assert snapshots.heroic_latest(APP) is None


def test_apply_refuses_an_id_that_cannot_have_snapshots(root: Path) -> None:
    write_game(root, GAME, app="../x")
    change = Change(STATE, state(launcher_args=""), (), "")
    result = apply_heroic("../x", change, label="A fix", finding_id="f")
    assert not result.ok and "Copy" in result.message


def test_apply_writes_nothing_when_the_snapshot_cannot_be_saved(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = write_game(root, GAME)
    before_text = path.read_text(encoding="utf-8")

    def fail(*_a: object, **_kw: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(snapshots, "record_heroic", fail)
    result = apply_heroic(APP, plan_heroic([Action("default_proton")], current()), label="A", finding_id="f")
    assert not result.ok and path.read_text(encoding="utf-8") == before_text


def test_a_failed_write_drops_the_snapshot(root: Path) -> None:
    write_game(root, GAME)
    change = plan_heroic([Action("default_proton")], current())
    result = apply_heroic(APP, change, label="A", finding_id="f", write=lambda *_a, **_kw: False)
    assert not result.ok and result.snapshot_id == "" and snapshots.heroic_latest(APP) is None


def test_a_write_the_validator_refuses_drops_the_snapshot(root: Path) -> None:
    write_game(root, GAME)
    change = plan_heroic([Action("default_proton")], current())

    def refuse(*_a: object, **_kw: object) -> bool:
        raise ValueError("bad")

    result = apply_heroic(APP, change, label="A", finding_id="f", write=refuse)
    assert not result.ok and "nothing was changed" in result.message and snapshots.heroic_latest(APP) is None


def test_a_write_that_does_not_read_back_is_rolled_back(root: Path) -> None:
    write_game(root, GAME)
    before = current()
    change = plan_heroic([Action("default_proton")], before)
    states = iter([before, state(launcher_args="something else"), before])
    result = apply_heroic(APP, change, label="A", finding_id="f", read=lambda _a: next(states),
                          write=lambda *_a, **_kw: True)
    assert not result.ok and result.snapshot_id == "" and snapshots.heroic_latest(APP) is None


def test_a_rollback_that_fails_keeps_the_snapshot(root: Path) -> None:
    write_game(root, GAME)
    before = current()
    change = plan_heroic([Action("default_proton")], before)
    odd = state(launcher_args="something else")
    states = iter([before, odd, odd])
    result = apply_heroic(APP, change, label="A", finding_id="f", read=lambda _a: next(states),
                          write=lambda *_a, **_kw: True)
    assert not result.ok and result.snapshot_id and snapshots.heroic_latest(APP) is not None


def test_undo_refuses_when_settings_changed_after_the_fix(root: Path) -> None:
    write_game(root, GAME)
    change = plan_heroic([Action("game_arg", value="-dx11")], current())
    assert apply_heroic(APP, change, label="A", finding_id="f").ok
    write_game(root, {**GAME, "launcherArgs": "-mine"})
    refused = undo_latest_heroic(APP)
    assert not refused.ok and refused.conflict and "-mine" in refused.message
    forced = undo_latest_heroic(APP, force=True)
    assert forced.ok and current() == change.before


def test_undo_when_already_back(root: Path) -> None:
    write_game(root, GAME)
    change = plan_heroic([Action("game_arg", value="-dx11")], current())
    assert apply_heroic(APP, change, label="A", finding_id="f").ok
    write_game(root, GAME)
    result = undo_latest_heroic(APP)
    assert result.ok and snapshots.heroic_latest(APP) is None


def test_undo_without_a_snapshot(root: Path) -> None:
    write_game(root, GAME)
    assert not undo_latest_heroic(APP).ok


def test_an_empty_own_build_is_not_planned_on(root: Path) -> None:
    write_game(root, {**GAME, "wineVersion": {}})
    assert fix_apply.read_heroic_state(APP) is None


# --- only what changes is written --------------------------------------------------------------------


def block(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))[APP]


def test_a_fix_that_sets_a_variable_writes_only_the_environment(root: Path) -> None:
    # The game inherits its wrappers and build from Heroic's defaults.
    (root / "config.json").write_text(json.dumps({"defaultSettings": {
        "wrapperOptions": [{"exe": "gamemoderun", "args": ""}],
        "wineVersion": {"bin": "/builds/ge/proton", "name": "GE-Proton9-20", "type": "proton"},
    }}), encoding="utf-8")
    path = write_game(root, {"winePrefix": "/prefixes/fancy"})
    change = plan_heroic([Action("env", key="DXVK_ASYNC", value="1")], current())
    assert apply_heroic(APP, change, label="A", finding_id="f").ok
    data = block(path)
    assert data["enviromentOptions"] == [{"key": "DXVK_ASYNC", "value": "1"}]
    assert not {"wrapperOptions", "launcherArgs", "wineVersion"} & set(data)

    assert undo_latest_heroic(APP).ok
    data = block(path)
    assert data["enviromentOptions"] == [] and current() == change.before
    assert not {"wrapperOptions", "launcherArgs", "wineVersion"} & set(data)


def test_writes_name_only_the_parts_that_differ(root: Path) -> None:
    write_game(root, GAME)
    before = current()
    change = plan_heroic([Action("default_proton")], before)
    calls: list[tuple[str, ...]] = []

    def record(*_a: object, parts: tuple[str, ...], **_kw: object) -> bool:
        calls.append(parts)
        return True

    moved = HeroicState(before.env, before.wrappers, "moved", None)
    states = iter([before, moved, before])
    result = apply_heroic(APP, change, label="A", finding_id="f", read=lambda _a: next(states), write=record)
    assert not result.ok
    # The fix writes the build; the rollback writes what the file has wrong: the build and the arguments.
    assert calls == [("wine",), ("launcher_args", "wine")]
