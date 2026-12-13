"""Diagnose for every launcher: Steam and shortcuts through the shared machine, Heroic, Lutris.

Heroic and Lutris are faked under tmp_path the way tests/test_heroic_config.py
and tests/test_lutris_check.py do; the machine is built directly, so nothing
here starts a process or reads this computer's launchers.
"""

from __future__ import annotations

import dataclasses
import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
import vdf

from protonshift.core import (
    compat_tool,
    diagnose,
    fix_pack,
    health,
    heroic,
    host,
    lutris,
    lutris_check,
    steam,
    vdf_config,
)
from protonshift.core.diagnose import Facts, GameRef, Machine, collect_game, rule_finding, to_row, when_holds
from protonshift.core.fix_pack import When, parse_rule
from protonshift.core.lutris import LutrisGame, LutrisInstall
from protonshift.core.snapshots import HeroicState
from protonshift.core.system_checks import Check

KERNEL32 = "0024:err:module:import_dll could not load kernel32.dll"


def rule(rule_id: str, match: dict[str, Any], severity: str = "blocking", actions: list | None = None
         ) -> fix_pack.Rule:
    return parse_rule({
        "id": rule_id, "title": f"Title of {rule_id}", "cause": "Because of a test.", "severity": severity,
        "match": match, "actions": actions or [], "source": "https://github.com/example/example/issues/1",
        "verified": "2026-11-16",
    })


BASE = Facts(
    app_id="100", steam_app=True, native=False, launch_options="%command%", launch_options_readable=True,
    compat_tool="GE-Proton10-12", proton_family="ge", proton_major=10, gpu_vendors=frozenset({"amd"}),
    session="wayland", log_lines=None, log_modified="",
)


def facts(**over: Any) -> Facts:
    return dataclasses.replace(BASE, **over)


HEROIC = facts(app_id="Fancy", steam_app=False, launch_options="", compat_tool="GE-Proton9-20",
               proton_family="ge", proton_major=9, launcher="heroic", runner="proton",
               wrappers=("/usr/bin/gamemoderun", "mangohud"), env=(("DXVK_HUD", "fps"),))


# --- pure: rules per launcher ------------------------------------------------------------------


def test_a_steam_only_rule_never_reaches_a_heroic_game() -> None:
    steam_only = rule("steam-only", {"log": ["could not load kernel32\\.dll"]})
    both = rule("both", {"launchers": ["steam", "heroic"], "log": ["could not load kernel32\\.dll"]})
    lines = (KERNEL32,)
    assert rule_finding(steam_only, dataclasses.replace(HEROIC, log_lines=lines)) is None
    found = rule_finding(both, dataclasses.replace(HEROIC, log_lines=lines))
    assert found is not None and found.from_log and found.origin == "log"
    # A shortcut counts as Steam.
    assert rule_finding(steam_only, facts(steam_app=False, log_lines=lines)) is not None
    # Lutris games are never matched.
    assert rule_finding(both, facts(launcher="lutris", log_lines=lines)) is None


def test_heroic_when_reads_wrappers_and_environment() -> None:
    def holds(when: dict[str, Any], f: Facts = HEROIC) -> bool:
        return when_holds(When(**{k: tuple(v) if isinstance(v, list) else v for k, v in when.items()}), f)

    assert holds({"launch_has": ["gamemoderun"]})  # the base name of a wrapper path
    assert holds({"launch_has": ["gamemoderun", "mangohud"]})
    assert not holds({"launch_has": ["gamescope"]})
    assert holds({"env_set": ["DXVK_HUD"]}) and not holds({"env_set": ["PROTON_LOG"]})
    assert holds({"env_unset": ["PROTON_LOG"]}) and not holds({"env_unset": ["DXVK_HUD"]})
    assert holds({"runner": ["proton"]}) and not holds({"runner": ["wine"]})
    assert holds({"proton_family": ["ge"], "proton_major_min": 9})
    # Settings that could not be read satisfy no condition on them.
    unread = dataclasses.replace(HEROIC, launch_options_readable=False)
    assert not holds({"env_unset": ["PROTON_LOG"]}, unread)
    # An unknown runner satisfies no runner condition.
    assert not holds({"runner": ["proton", "wine"]}, dataclasses.replace(HEROIC, runner=""))


def test_steam_runner() -> None:
    proton = When(runner=("proton",))
    assert when_holds(proton, BASE)
    assert not when_holds(When(runner=("wine",)), BASE)
    assert not when_holds(proton, facts(native=True))
    assert not when_holds(proton, facts(compat_tool="steamlinuxruntime_sniper"))
    # A shortcut runs through Proton only when a build is forced for it.
    assert not when_holds(proton, facts(steam_app=False, compat_tool=""))
    assert when_holds(proton, facts(steam_app=False, compat_tool="GE-Proton9-20"))


def test_heroic_setting_evidence_names_the_setting() -> None:
    r = rule("heroic-wrapper", {"launchers": ["heroic"], "when": {"launch_has": ["gamemoderun"]}}, "likely")
    found = rule_finding(r, HEROIC)
    assert found is not None and found.evidence == "/usr/bin/gamemoderun" and not found.from_log


@pytest.mark.parametrize(("name", "expected"), [
    ("GE-Proton9-20", ("ge", 9)),
    ("Proton - GE-Proton8-25", ("ge", 8)),
    ("proton-cachyos-10.0-20250807-slr", ("cachyos", 10)),
    ("Proton - Proton 9.0 (Beta)", ("", None)),  # a display name proton_build does not know: unknown
    ("Wine-GE-Proton8-26", ("", None)),
    ("", ("", None)),
])
def test_heroic_proton_facts(name: str, expected: tuple[str, int | None]) -> None:
    assert diagnose.heroic_proton_facts(name) == expected


def test_to_row_markers_are_opt_in() -> None:
    f = diagnose.Finding("vulkan", "blocking", "T", "C", "", "", "", "system", (), about_pc=True)
    assert "aboutPc" not in to_row(f)
    row = to_row(f, markers=True)
    assert row["aboutPc"] is True and row["fromLog"] is False


def test_system_rows_mark_the_pc_checks() -> None:
    checks = [Check("vulkan", "problem", "t", "d", ""), Check("vulkan-32bit", "ok", "t", "d", ""),
              Check("disk-library", "problem", "t", "d", "")]
    rows = {f.id: f for f in diagnose.diagnose(BASE, rules=[], launch_findings=[], checks=checks)}
    assert rows["vulkan"].about_pc and rows["vulkan-32bit"].about_pc
    assert not rows["disk-library"].about_pc  # the disk checks are about the game


# --- batch readers ------------------------------------------------------------------------------


def test_batch_readers_agree_with_the_single_readers(tmp_path: Path) -> None:
    localconfig = tmp_path / "localconfig.vdf"
    config_vdf = tmp_path / "config.vdf"
    apps = {"100": {"LaunchOptions": "gamemoderun %command%"}, "200": {"Other": "x"}, "300": "odd"}
    localconfig.write_text(vdf.dumps(
        {"UserLocalConfigStore": {"Software": {"Valve": {"Steam": {"apps": apps}}}}}), encoding="utf-8")
    mapping = {"100": {"name": "GE-Proton9-20", "config": "", "priority": "250"}, "200": "proton_9"}
    config_vdf.write_text(vdf.dumps(
        {"InstallConfigStore": {"Software": {"Valve": {"Steam": {"CompatToolMapping": mapping}}}}}), encoding="utf-8")
    all_lo = vdf_config.read_all_launch_options(localconfig)
    all_ct = vdf_config.read_all_compat_tools(config_vdf)
    assert all_lo is not None and all_ct is not None
    for app in ("100", "200", "300", "999"):
        assert vdf_config.read_launch_options(localconfig, app) == (True, all_lo.get(app, ""))
        assert compat_tool.read_compat_tool(config_vdf, app) == (True, all_ct.get(app, ""))


def test_batch_readers_tell_unreadable_from_empty(tmp_path: Path) -> None:
    broken = tmp_path / "broken.vdf"
    broken.write_text('"a" { "b" ', encoding="utf-8")
    assert vdf_config.read_all_launch_options(broken) is None
    assert vdf_config.read_all_compat_tools(broken) is None
    assert vdf_config.read_all_launch_options(tmp_path / "missing.vdf") == {}
    assert vdf_config.read_all_compat_tools(tmp_path / "missing.vdf") == {}
    odd = tmp_path / "odd.vdf"
    odd.write_text(vdf.dumps({"UserLocalConfigStore": {"Software": {"Valve": {"Steam": "text"}}}}), encoding="utf-8")
    assert vdf_config.read_all_launch_options(odd) is None


# --- the shared machine, Steam ----------------------------------------------------------------------


def test_collect_game_with_a_given_machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    game = tmp_path / "game"
    game.mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("PROTON_LOG_DIR", str(tmp_path))
    machine = Machine(
        launch_options={"100": "gamemoderun %command%"}, compat_tools={"100": "GE-Proton9-20"},
        localconfig=tmp_path / "lc.vdf", config_vdf=tmp_path / "c.vdf", steam_files=True,
        available_tools=("", "GE-Proton9-20"), steam_running=True, tool_exists=lambda _n: False,
        host_checks=(Check("vulkan", "problem", "No Vulkan", "d", ""),),
    )
    report = collect_game(GameRef("steam", "100", install_path=str(game)), machine)
    found = {f.id: f for f in report.findings}
    assert "wrapper-missing-gamemoderun" in found and found["vulkan"].about_pc
    assert report.state is not None and report.state.launch_options == "gamemoderun %command%"
    assert report.can_apply and report.settings_readable and report.launcher_running is True
    assert report.source == "steam" and report.log_modified_at is None

    unread = dataclasses.replace(machine, launch_options=None)
    report = collect_game(GameRef("steam", "100", install_path=str(game)), unread)
    assert not report.settings_readable and report.settings_reason and report.state is None


def test_a_log_sets_its_modification_time(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PROTON_LOG_DIR", str(tmp_path))
    log = tmp_path / "steam-100.log"
    log.write_text(KERNEL32 + "\n", encoding="utf-8")
    os.utime(log, (1_000_000, 1_000_000))
    machine = Machine(launch_options={}, compat_tools={}, localconfig=tmp_path / "lc", config_vdf=tmp_path / "c",
                      tool_exists=lambda _n: True)
    report = collect_game(GameRef("steam", "100", install_path=str(tmp_path)), machine)
    assert report.log_modified_at == 1_000_000
    assert next(f for f in report.findings if f.id == "log-read").from_log


def test_game_ref_from_row() -> None:
    ref = GameRef.from_row({"appId": "abc", "source": "heroic", "store": "epic", "installPath": "/g",
                            "compatdataPath": "", "prefixKind": "none"})
    assert ref == GameRef("heroic", "abc", install_path="/g", native=True, store="epic")
    shortcut = GameRef.from_row({"appId": "3000000000", "source": "shortcut", "store": "shortcut",
                                 "launchOptions": "mangohud %command%"}, protondb_tier="gold")
    assert shortcut.shortcut_options == "mangohud %command%" and shortcut.protondb_tier == "gold"
    assert GameRef.from_row({"appId": "100"}).source == "steam"


def test_an_unknown_source_is_not_checked() -> None:
    report = collect_game(GameRef("itch", "1"), Machine())
    assert not report.settings_readable and not report.can_apply


# --- Heroic -------------------------------------------------------------------------------------------


APP = "Fancy"


@pytest.fixture
def heroic_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "heroic"
    (root / "GamesConfig").mkdir(parents=True)
    monkeypatch.setattr(heroic, "HEROIC_ROOTS", [root])
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    return root


def heroic_game(root: Path, block: dict[str, Any], app: str = APP) -> None:
    path = root / "GamesConfig" / f"{app}.json"
    path.write_text(json.dumps({app: block, "version": "v0", "explicit": True}), encoding="utf-8")


def heroic_log(tmp_path: Path, text: str, app: str = APP) -> Path:
    log = tmp_path / "state" / "Heroic" / "logs" / "games" / f"{app}_legendary" / "launch.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(text, encoding="utf-8")
    return log


def proton_build(tmp_path: Path) -> dict[str, str]:
    program = tmp_path / "builds" / "GE-Proton9-20" / "proton"
    program.parent.mkdir(parents=True, exist_ok=True)
    program.write_text("", encoding="utf-8")
    return {"bin": str(program), "name": "GE-Proton9-20", "type": "proton"}


def heroic_machine(root: Path, *rules: fix_pack.Rule, **over: Any) -> Machine:
    fields: dict[str, Any] = {"heroic_root": root, "rules": rules, "tool_exists": lambda _n: True,
                              "heroic_running": False}
    fields.update(over)
    return Machine(**fields)


def heroic_ref(tmp_path: Path, **over: Any) -> GameRef:
    install = tmp_path / "Games" / APP
    install.mkdir(parents=True, exist_ok=True)
    fields: dict[str, Any] = {"install_path": str(install), "store": "epic"}
    fields.update(over)
    return GameRef("heroic", APP, **fields)


HEROIC_RULE = rule("heroic-kernel32", {"launchers": ["steam", "heroic"], "log": ["could not load kernel32\\.dll"]},
                   actions=[{"type": "env", "key": "DXVK_ASYNC", "value": "1"}])
STEAM_RULE = rule("steam-kernel32", {"log": ["could not load kernel32\\.dll"]})
WRAPPER_RULE = rule("heroic-gamemode", {"launchers": ["heroic"], "when": {"launch_has": ["gamemoderun"],
                                                                          "runner": ["proton"]}}, "likely")


def test_heroic_game(tmp_path: Path, heroic_root: Path) -> None:
    heroic_game(heroic_root, {
        "wineVersion": proton_build(tmp_path),
        "wrapperOptions": [{"exe": "gamemoderun", "args": ""}],
        "enviromentOptions": [{"key": "DXVK_HUD", "value": "fps"}],
        "verboseLogs": True,
    })
    heroic_log(tmp_path, f"start\n{KERNEL32}\n")
    machine = heroic_machine(heroic_root, HEROIC_RULE, STEAM_RULE, WRAPPER_RULE)
    report = collect_game(heroic_ref(tmp_path), machine)
    found = {f.id: f for f in report.findings}
    assert "heroic-kernel32" in found and "steam-kernel32" not in found
    assert found["heroic-kernel32"].from_log and found["heroic-kernel32"].severity == "blocking"
    assert "heroic-gamemode" in found
    assert found["log-read"].evidence.endswith("launch.log")
    assert "heroic-wine-ok" in found and not any(fid.startswith("user-") for fid in found)
    assert report.source == "heroic" and report.settings_readable and report.can_apply
    assert isinstance(report.state, HeroicState)
    assert report.state.env == (("DXVK_HUD", "fps"),) and report.state.wine is not None
    assert report.log_modified_at is not None and report.launcher_running is False
    assert report.paths == (None, None)


def test_heroic_wine_build_is_not_proton(tmp_path: Path, heroic_root: Path) -> None:
    wine = tmp_path / "builds" / "w" / "bin" / "wine"
    wine.parent.mkdir(parents=True)
    wine.write_text("", encoding="utf-8")
    (wine.parent / "wineserver").write_text("", encoding="utf-8")
    heroic_game(heroic_root, {"wineVersion": {"bin": str(wine), "name": "Wine-GE-Proton8-26", "type": "wine",
                                              "wineserver": str(wine.parent / "wineserver")},
                              "wrapperOptions": [{"exe": "gamemoderun", "args": ""}]})
    report = collect_game(heroic_ref(tmp_path), heroic_machine(heroic_root, WRAPPER_RULE))
    assert "heroic-gamemode" not in {f.id for f in report.findings}


def test_heroic_settings_unreadable(tmp_path: Path, heroic_root: Path) -> None:
    (heroic_root / "GamesConfig" / f"{APP}.json").write_text("{ not json", encoding="utf-8")
    report = collect_game(heroic_ref(tmp_path), heroic_machine(heroic_root, WRAPPER_RULE))
    assert not report.settings_readable and report.settings_reason == "Heroic's settings file could not be read"
    assert report.state is None and not report.can_apply
    assert "heroic-settings-unreadable" in {f.id for f in report.findings}


def test_heroic_log_that_cannot_be_read_is_context(tmp_path: Path, heroic_root: Path,
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    heroic_game(heroic_root, {"wineVersion": proton_build(tmp_path)})
    heroic_log(tmp_path, KERNEL32)

    def denied(*_a: object, **_kw: object) -> None:
        raise PermissionError("no")

    monkeypatch.setattr(diagnose.proton_log, "read_tail", denied)
    report = collect_game(heroic_ref(tmp_path), heroic_machine(heroic_root, HEROIC_RULE))
    found = {f.id: f for f in report.findings}
    assert found["log-unreadable"].severity == "context"
    assert "heroic-kernel32" not in found and report.log_modified_at is None


def test_heroic_without_a_log(tmp_path: Path, heroic_root: Path) -> None:
    heroic_game(heroic_root, {"wineVersion": proton_build(tmp_path), "verboseLogs": True})
    found = {f.id for f in collect_game(heroic_ref(tmp_path), heroic_machine(heroic_root)).findings}
    assert "log-waiting" in found
    heroic_game(heroic_root, {"wineVersion": proton_build(tmp_path), "verboseLogs": False})
    found = {f.id for f in collect_game(heroic_ref(tmp_path), heroic_machine(heroic_root)).findings}
    assert "log-waiting" not in found and "heroic-verbose-logs-off" in found


def test_a_native_heroic_game_gets_no_wine_findings(tmp_path: Path, heroic_root: Path) -> None:
    heroic_game(heroic_root, {"wineVersion": {"bin": "/gone/proton", "name": "GE-Proton9-20", "type": "proton"}})
    heroic_log(tmp_path, KERNEL32)
    report = collect_game(heroic_ref(tmp_path, native=True), heroic_machine(heroic_root, HEROIC_RULE))
    found = {f.id for f in report.findings}
    assert not any(fid.startswith(("heroic-wine", "log-", "heroic-kernel32", "disk-prefix")) for fid in found)
    assert report.native


def test_heroic_id_outside_the_snapshot_pattern_cannot_apply(tmp_path: Path, heroic_root: Path) -> None:
    app = "_odd"
    heroic_game(heroic_root, {}, app=app)
    report = collect_game(GameRef("heroic", app, install_path=str(tmp_path), store="sideload"),
                          heroic_machine(heroic_root))
    assert report.settings_readable and report.state is not None and not report.can_apply


def test_heroic_flatpak_vulkan_is_unknown(tmp_path: Path, heroic_root: Path) -> None:
    heroic_game(heroic_root, {})
    machine = heroic_machine(heroic_root, heroic_flatpak=True,
                             host_checks=(Check("vulkan", "ok", "Vulkan works", "d", ""),))
    found = {f.id: f for f in collect_game(heroic_ref(tmp_path), machine).findings}
    assert found["vulkan"].severity == "context" and found["vulkan"].cause.startswith("Heroic runs as a Flatpak")


# --- ProtonShift's own Flatpak -------------------------------------------------------------------------


def sandboxed(root: Path, host_root: Path, **over: Any) -> Machine:
    return heroic_machine(root, sandboxed=True, host_root=host_root, **over)


def test_in_the_sandbox_a_build_under_usr_is_tested_on_the_host(tmp_path: Path, heroic_root: Path) -> None:
    host_root = tmp_path / "run-host"
    (host_root / "usr" / "bin").mkdir(parents=True)
    (host_root / "usr" / "bin" / "proton").write_text("", encoding="utf-8")
    heroic_game(heroic_root, {"wineVersion": {"bin": "/usr/bin/proton", "name": "System", "type": "proton"}})
    found = {f.id: f for f in collect_game(heroic_ref(tmp_path), sandboxed(heroic_root, host_root)).findings}
    assert found["heroic-wine-ok"].severity == "ok"
    # Gone on the host: a real finding, worded with the path the user knows.
    (host_root / "usr" / "bin" / "proton").unlink()
    found = {f.id: f for f in collect_game(heroic_ref(tmp_path), sandboxed(heroic_root, host_root)).findings}
    assert "heroic-wine-gone-no-default" in found


def test_in_the_sandbox_without_host_os_a_build_is_not_checked(tmp_path: Path, heroic_root: Path) -> None:
    heroic_game(heroic_root, {"wineVersion": {"bin": "/opt/wine/bin/proton", "name": "Opt", "type": "proton"},
                              "wrapperOptions": [{"exe": "/opt/tools/strace", "args": ""}]})
    report = collect_game(heroic_ref(tmp_path), sandboxed(heroic_root, tmp_path / "no-host"))
    found = {f.id: f for f in report.findings}
    assert found["heroic-wine-unchecked"].severity == "context"
    assert not any(fid.startswith(("heroic-wine-gone", "heroic-wrapper-missing")) for fid in found)
    assert found["heroic-wrapper-unchecked-strace"].severity == "context"


def test_host_view(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    host_root = tmp_path / "run-host"
    (host_root / "usr").mkdir(parents=True)
    machine = Machine(sandboxed=True, host_root=host_root)
    assert diagnose.host_view("/usr/bin/wine", machine) == host_root / "usr" / "bin" / "wine"
    assert diagnose.host_view("/opt/x", machine) is None
    assert diagnose.host_view(tmp_path / "home" / "x", machine) == tmp_path / "home" / "x"
    assert diagnose.host_view("/usr/bin/wine", Machine()) == Path("/usr/bin/wine")
    assert diagnose.host_view("/usr/bin/wine", Machine(sandboxed=True, host_root=tmp_path / "none")) is None


# --- Lutris ---------------------------------------------------------------------------------------------


@pytest.fixture
def lutris_isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lutris, "UMU_SYSTEM_DIRS", (tmp_path / "sys-share",))
    monkeypatch.setattr(lutris_check, "SYSTEM_WINE_PATHS", {})
    monkeypatch.setattr(lutris_check, "SANDBOX_DIRS", (tmp_path / "sandboxed",))
    monkeypatch.setenv("HOME", str(tmp_path))


def lutris_game(tmp_path: Path, runner: str = "wine", yml: str | None = None) -> LutrisGame:
    data = tmp_path / "lutris"
    (data / "runners" / "wine" / "lutris-7").mkdir(parents=True, exist_ok=True)
    (data / "runners" / "wine" / "lutris-7" / "bin").mkdir(exist_ok=True)
    (data / "runners" / "wine" / "lutris-7" / "bin" / "wine").write_text("", encoding="utf-8")
    install = LutrisInstall(data_dir=data, config_dir=data)
    folder = tmp_path / "Games" / "game"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "game.exe").write_text("", encoding="utf-8")
    config = install.games_dir / "game-1.yml"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(yml if yml is not None else
                      f"game:\n  exe: {folder / 'game.exe'}\nwine:\n  version: lutris-7\n", encoding="utf-8")
    return LutrisGame("game", "Game", folder, None, runner=runner, directory=str(folder), config_path=config,
                      install=install)


def test_lutris_game_gets_no_rules_and_never_applies(tmp_path: Path, lutris_isolated: None) -> None:
    game = lutris_game(tmp_path)
    everywhere = rule("everywhere", {"launchers": ["steam", "heroic"],
                                     "when": {"env_set": ["PROTON_LOG"], "env_unset": ["DXVK_HUD"]}}, "likely")
    machine = Machine(rules=(everywhere,), tool_exists=lambda _n: True)
    report = collect_game(GameRef("lutris", "game", lutris=game), machine)
    found = {f.id for f in report.findings}
    assert "everywhere" not in found and "lutris-no-log" in found and "lutris-exe-ok" in found
    assert not any(fid.startswith("log-") for fid in found)
    assert report.state is None and not report.can_apply and report.settings_readable
    assert report.source == "lutris"


def test_lutris_game_is_found_again_by_slug(tmp_path: Path, lutris_isolated: None,
                                            monkeypatch: pytest.MonkeyPatch) -> None:
    game = lutris_game(tmp_path)
    calls = []

    def discover() -> list[LutrisGame]:
        calls.append(1)
        return [game]

    monkeypatch.setattr(lutris, "discover_lutris_games", discover)
    machine = Machine(tool_exists=lambda _n: True)
    assert collect_game(GameRef("lutris", "game"), machine).settings_readable
    assert collect_game(GameRef("lutris", "game"), machine).settings_readable
    assert calls == [1]  # read once per machine
    gone = collect_game(GameRef("lutris", "other"), machine)
    assert not gone.settings_readable and gone.settings_reason == "Lutris no longer lists this game"


def test_lutris_runner_not_covered(tmp_path: Path, lutris_isolated: None) -> None:
    game = lutris_game(tmp_path, runner="dosbox")
    machine = Machine(tool_exists=lambda _n: True, host_checks=(Check("vulkan", "problem", "t", "d", ""),))
    report = collect_game(GameRef("lutris", "game", lutris=game), machine)
    assert [f.id for f in report.findings] == ["lutris-not-covered"]
    assert not report.settings_readable and report.settings_reason == "Diagnose does not cover dosbox games"


def test_lutris_settings_unreadable(tmp_path: Path, lutris_isolated: None) -> None:
    game = lutris_game(tmp_path, yml="game: &anchor\n  exe: x\n")
    report = collect_game(GameRef("lutris", "game", lutris=game), Machine(tool_exists=lambda _n: True))
    assert not report.settings_readable
    assert "lutris-settings-unchecked" in {f.id for f in report.findings}


def test_lutris_native_game_gets_no_wine_findings(tmp_path: Path, lutris_isolated: None) -> None:
    game = lutris_game(tmp_path, runner="linux", yml="game:\n  exe: start.sh\n")
    script = Path(game.directory) / "start.sh"
    script.write_text("#!/bin/sh\n", encoding="utf-8")
    script.chmod(0o755)
    report = collect_game(GameRef("lutris", "game", lutris=game), Machine(tool_exists=lambda _n: True))
    assert report.native
    assert not any(f.id.startswith(("lutris-wine", "lutris-umu", "lutris-prefix", "disk-prefix"))
                   for f in report.findings)


def test_lutris_in_the_sandbox_does_not_call_system_builds_gone(tmp_path: Path, lutris_isolated: None) -> None:
    game = lutris_game(tmp_path, yml=f"game:\n  exe: {tmp_path / 'Games' / 'game' / 'game.exe'}\n"
                                     "wine:\n  version: System wine-9\n")
    machine = Machine(tool_exists=lambda _n: True, sandboxed=True, host_root=tmp_path / "no-host")
    found = {f.id: f for f in collect_game(GameRef("lutris", "game", lutris=game), machine).findings}
    assert "lutris-wine-gone" not in found and found["lutris-wine-unchecked"].severity == "context"


# --- gather_machine -------------------------------------------------------------------------------------


def test_gather_machine_reads_both_steam_files_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "steam"
    (root / "steamapps").mkdir(parents=True)
    (root / "config").mkdir()
    (root / "userdata" / "12345" / "config").mkdir(parents=True)
    local = {"UserLocalConfigStore": {"Software": {"Valve": {"Steam": {"apps": {"100": {"LaunchOptions": "x"}}}}}}}
    (root / "userdata" / "12345" / "config" / "localconfig.vdf").write_text(vdf.dumps(local), encoding="utf-8")
    (root / "config" / "config.vdf").write_text(vdf.dumps({"InstallConfigStore": {}}), encoding="utf-8")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(steam, "STEAM_ROOTS", [root])
    monkeypatch.setattr(heroic, "HEROIC_ROOTS", [])
    monkeypatch.setattr(diagnose.gpu, "get_gpu_info", list)
    monkeypatch.setattr(host, "in_flatpak", lambda: False)
    ran: list[list[str]] = []

    def run(argv: list[str], **_kw: object) -> subprocess.CompletedProcess:
        ran.append(argv)
        return subprocess.CompletedProcess(argv, 1, "", "")

    machine = diagnose.gather_machine(run=run)
    assert machine.steam_root == root and machine.launch_options == {"100": "x"} and machine.compat_tools == {}
    assert machine.steam_files and machine.steam_running is False and machine.heroic_running is False
    assert machine.heroic_root is None and machine.rules
    assert ["pgrep", "-x", "steam"] in ran and ["pgrep", "-x", "heroic"] in ran


def test_in_the_sandbox_a_flatpak_heroics_own_usr_is_not_the_host(tmp_path: Path, heroic_root: Path) -> None:
    host_root = tmp_path / "run-host"
    (host_root / "usr" / "bin").mkdir(parents=True)
    (host_root / "usr" / "bin" / "wine").write_text("", encoding="utf-8")
    heroic_game(heroic_root, {"wineVersion": {"bin": "/usr/bin/wine", "name": "Flatpak wine", "type": "wine",
                                              "wineserver": "/usr/bin/wineserver"}})
    machine = sandboxed(heroic_root, host_root, heroic_flatpak=True)
    found = {f.id for f in collect_game(heroic_ref(tmp_path), machine).findings}
    assert "heroic-wine-unchecked" in found and "heroic-wine-ok" not in found


def test_path_state_outside_and_inside_the_sandbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    (home / "game").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    host_root = tmp_path / "run-host"
    (host_root / "usr" / "bin").mkdir(parents=True)
    (host_root / "usr" / "bin" / "wine").write_text("", encoding="utf-8")
    outside = Machine()
    inside = Machine(sandboxed=True, host_root=host_root)
    # Outside: the path as given.
    assert outside.path_state(home / "game") is True
    assert outside.path_state(home / "gone") is False
    # Inside: the home folder as is, /usr through the host mapping, anything else unseen.
    assert inside.path_state(home / "game") is True
    assert inside.path_state(home / "gone") is False
    assert inside.path_state(Path("/usr/bin/wine")) is True
    assert inside.path_state(Path("/usr/bin/not-there")) is False
    assert inside.path_state(Path("/opt/wine/bin/wine")) is None
    assert Machine(sandboxed=True, host_root=tmp_path / "none").path_state(Path("/usr/bin/wine")) is None


def test_gather_machine_knows_when_it_is_sandboxed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(steam, "STEAM_ROOTS", [])
    monkeypatch.setattr(heroic, "HEROIC_ROOTS", [])
    monkeypatch.setattr(diagnose.gpu, "get_gpu_info", list)
    monkeypatch.setattr(diagnose.tool_check, "is_tool_available", lambda _n: False)
    monkeypatch.setattr(host, "in_flatpak", lambda: True)
    machine = diagnose.gather_machine(run=lambda argv, **_kw: subprocess.CompletedProcess(argv, 1, "", ""))
    assert machine.sandboxed and machine.host_root == steam.FLATPAK_HOST_ROOT
    assert machine.path_state(Path("/opt/nothing-here")) is None


# --- a game whose folder Heroic or Steam does not know ------------------------------------------------


def test_heroic_game_without_a_folder_is_never_attention(tmp_path: Path, heroic_root: Path) -> None:
    heroic_game(heroic_root, {"wineVersion": proton_build(tmp_path), "verboseLogs": True})
    report = collect_game(GameRef("heroic", APP, store="sideload"), heroic_machine(heroic_root))
    found = {f.id: f for f in report.findings}
    assert "heroic-install-missing" not in found
    assert found["heroic-install-unchecked"].severity == "context"
    assert health.assess(report).state != "attention"


def test_heroic_browser_app_is_not_covered(tmp_path: Path, heroic_root: Path) -> None:
    # A stale Wine config must not make a browser app look like a Windows game.
    heroic_game(heroic_root, {"wineVersion": {"bin": str(tmp_path / "gone" / "wine"), "name": "W", "type": "wine"}})
    ref = GameRef.from_row({"source": "heroic", "appId": APP, "store": "sideload", "platform": "browser",
                            "installPath": "", "prefixKind": "wine"})
    assert ref.platform == "browser"
    report = collect_game(ref, heroic_machine(heroic_root))
    assert [f.id for f in report.findings] == ["heroic-not-covered"]
    assert not report.settings_readable and not report.can_apply and report.source == "heroic"
    assert health.assess(report).state == "unknown"


def test_a_row_carries_the_platform_of_a_heroic_game_only() -> None:
    assert GameRef.from_row({"source": "heroic", "platform": "linux"}).platform == "linux"
    assert GameRef.from_row({"source": "steam", "platform": "browser"}).platform == ""
    assert GameRef.from_row({"source": "heroic"}).platform == ""


def test_library_row_of_a_heroic_game_holds_its_platform() -> None:
    from protonshift.controllers.games_controller import _heroic_to_dict

    game = heroic.HeroicGame(app_id="x", name="X", store="sideload", install_path=None, prefix_path=None,
                             platform="browser")
    row = _heroic_to_dict(game)
    assert row["platform"] == "browser" and isinstance(row["platform"], str)
    assert GameRef.from_row(row).platform == "browser"


def shortcut_ref(**over: Any) -> GameRef:
    fields: dict[str, Any] = {"shortcut_options": "%command%"}
    fields.update(over)
    return GameRef("shortcut", "3000000000", **fields)


def test_shortcut_without_a_start_in_folder_is_never_attention(monkeypatch: pytest.MonkeyPatch,
                                                              tmp_path: Path) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    machine = Machine(launch_options={}, compat_tools={}, tool_exists=lambda _n: True)
    report = collect_game(shortcut_ref(), machine)
    found = {f.id: f for f in report.findings}
    assert "install-missing" not in found and found["install-unchecked"].severity == "context"
    assert health.assess(report).state != "attention"


def test_shortcut_start_in_folder_goes_through_the_machines_path_state(monkeypatch: pytest.MonkeyPatch,
                                                                        tmp_path: Path) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    folder = tmp_path / "start"
    folder.mkdir()
    machine = Machine(launch_options={}, compat_tools={}, tool_exists=lambda _n: True)
    ok = collect_game(shortcut_ref(install_path=str(folder)), machine)
    assert "install-missing" not in {f.id for f in ok.findings}

    gone = collect_game(shortcut_ref(install_path=str(tmp_path / "gone")), machine)
    missing = next(f for f in gone.findings if f.id == "install-missing")
    assert missing.severity == "blocking" and "Start In" in missing.title
    assert health.assess(gone).state == "attention"

    # In ProtonShift's Flatpak a folder the sandbox cannot see is not a missing one.
    blind = dataclasses.replace(machine, sandboxed=True)
    unseen = collect_game(shortcut_ref(install_path="/mnt/elsewhere/Start"), blind)
    assert "install-missing" not in {f.id for f in unseen.findings}
    assert "install-unchecked" in {f.id for f in unseen.findings}


# --- the PC checks to publish -------------------------------------------------------------------------


VULKAN = (Check("vulkan", "problem", "No Vulkan", "no driver", "install one"),
          Check("vulkan-32bit", "problem", "No 32-bit Vulkan", "none", "install"),
          Check("other", "problem", "Something else", "d", "f"))


def pc(**over: Any) -> list[Check]:
    return diagnose.pc_checks(Machine(host_checks=VULKAN, **over))


@pytest.mark.parametrize("over", [
    {},  # no launcher found
    {"steam_flavor": "native"},
    {"steam_flavor": "flatpak", "heroic_root": Path("/h"), "heroic_flatpak": False},
    {"steam_flavor": "flatpak", "lutris_flatpak": False},
    {"heroic_root": Path("/h"), "heroic_flatpak": True, "lutris_flatpak": False},
    {"steam_flavor": "unknown", "heroic_root": Path("/h"), "heroic_flatpak": False},
])
def test_pc_checks_are_published_as_read_with_a_native_launcher_or_none(over: dict[str, Any]) -> None:
    assert pc(**over) == list(VULKAN)


@pytest.mark.parametrize("over", [
    {"steam_flavor": "flatpak"},
    {"heroic_root": Path("/h"), "heroic_flatpak": True},
    {"lutris_flatpak": True},
    {"steam_flavor": "flatpak", "heroic_root": Path("/h"), "heroic_flatpak": True, "lutris_flatpak": True},
])
def test_pc_checks_are_unknown_when_every_launcher_is_a_flatpak(over: dict[str, Any]) -> None:
    vulkan, vulkan32, other = pc(**over)
    for check in (vulkan, vulkan32):
        assert check.state == "unknown" and check.fix == ""
        assert "Flatpaks" in check.detail and "graphics drivers" in check.detail
        assert "not checked" in check.detail
    assert (vulkan.id, vulkan32.id) == ("vulkan", "vulkan-32bit")
    assert other == VULKAN[2]  # not about the host's drivers: never demoted


# --- the pack in use ----------------------------------------------------------------------------------


def _downloaded_pack(home: Path, revision: str = "2030.01.1") -> None:
    store = home / ".config" / "protonshift" / "fix-pack"
    store.mkdir(parents=True)
    only_here = {
        "id": "only-in-the-download", "title": "Found only in the download", "cause": "Because of a test.",
        "severity": "advice", "match": {"app_ids": ["100"]}, "actions": [],
        "source": "https://github.com/example/example/issues/1", "verified": "2026-11-16",
    }
    (store / "pack.json").write_text(json.dumps({
        "format": fix_pack.PACK_FORMAT, "version": fix_pack.PACK_VERSION, "revision": revision,
        "rules": [only_here],
    }), encoding="utf-8")


def _quiet_run(*_a: Any, **_k: Any) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess([], 1, "", "")


def test_the_machine_and_the_report_carry_the_bundled_pack(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    machine = diagnose.gather_machine(run=_quiet_run)
    bundled = fix_pack.load_bundled_pack()
    assert (machine.pack_revision, machine.pack_origin) == (bundled.revision, "bundled")
    assert len(machine.rules) == len(bundled.rules)
    report = collect_game(GameRef("steam", "100", install_path=str(tmp_path)), machine)
    assert (report.pack_revision, report.pack_origin) == (bundled.revision, "bundled")


def test_a_downloaded_pack_supplies_the_rules_and_is_named(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PROTON_LOG_DIR", str(tmp_path))
    _downloaded_pack(tmp_path)
    machine = diagnose.gather_machine(run=_quiet_run)
    assert (machine.pack_revision, machine.pack_origin) == ("2030.01.1", "downloaded")
    assert [r.id for r in machine.rules] == ["only-in-the-download"]
    machine = dataclasses.replace(machine, launch_options={}, compat_tools={}, localconfig=tmp_path / "lc",
                                  config_vdf=tmp_path / "c", tool_exists=lambda _n: True)
    report = collect_game(GameRef("steam", "100", install_path=str(tmp_path)), machine)
    assert "only-in-the-download" in {f.id for f in report.findings}
    assert (report.pack_revision, report.pack_origin) == ("2030.01.1", "downloaded")


def test_the_pack_is_named_on_every_path(tmp_path: Path, heroic_root: Path) -> None:
    machine = Machine(pack_revision="2030.01.1", pack_origin="downloaded", heroic_root=heroic_root,
                      tool_exists=lambda _n: True)
    refs = [
        GameRef("itch", "1"),
        GameRef("steam", "100", install_path=str(tmp_path)),
        GameRef("heroic", "Fancy", store="epic", install_path=str(tmp_path)),
        GameRef("lutris", "nothing-here"),
    ]
    for ref in refs:
        report = collect_game(ref, machine)
        assert (report.pack_revision, report.pack_origin) == ("2030.01.1", "downloaded"), ref.source
    # Lutris with a game, and a covered runner
    lutris_report = collect_game(GameRef("lutris", "x", native=True), machine)
    assert lutris_report.pack_origin == "downloaded"
