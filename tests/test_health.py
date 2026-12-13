"""Library health: states and headlines from a report, the scan, and what a scan costs per game."""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import vdf

from protonshift.core import (
    diagnose,
    gpu,
    health,
    heroic,
    heroic_log,
    host,
    lutris,
    snapshots,
    steam,
    system_checks,
    tool_check,
)
from protonshift.core.diagnose import Finding, GameRef, Machine, Report
from protonshift.core.health import Health, assess, key, scan
from protonshift.core.lutris import LutrisGame, LutrisInstall
from protonshift.core.snapshots import GameState


def finding(fid: str, severity: str, *, about_pc: bool = False, from_log: bool = False) -> Finding:
    return Finding(fid, severity, f"Title {fid}", "", "", "", "", "check", (), about_pc=about_pc, from_log=from_log)


def report(*findings: Finding, **over: Any) -> Report:
    fields: dict[str, Any] = {
        "app_id": "100", "findings": list(findings), "summary": "", "state": None, "can_apply": False,
        "steam_running": None, "log_path": "", "paths": (None, None),
    }
    fields.update(over)
    return Report(**fields)


AFTER_LOG = datetime.fromtimestamp(2_000, tz=UTC)
BEFORE_LOG = datetime.fromtimestamp(500, tz=UTC)


# --- assess -------------------------------------------------------------------------------------------


def test_attention() -> None:
    h = assess(report(finding("a", "blocking"), finding("b", "likely")))
    assert h == Health("attention", 1, 1, "Won't start: Title a")
    h = assess(report(finding("a", "blocking"), finding("b", "blocking")))
    assert h == Health("attention", 2, 0, "Won't start: 2 problems")


def test_look() -> None:
    assert assess(report(finding("b", "likely"), finding("c", "advice"))) == Health("look", 0, 1, "Worth a look: Title b")
    assert assess(report(finding("b", "likely"), finding("c", "likely"))).headline == "2 things to look at"


def test_ok() -> None:
    assert assess(report(finding("c", "advice"), finding("d", "context"), finding("e", "ok"))) == \
        Health("ok", 0, 0, "No problems found")


def test_findings_about_this_pc_never_count() -> None:
    h = assess(report(finding("vulkan", "blocking", about_pc=True), finding("vulkan-32bit", "likely", about_pc=True)))
    assert h.state == "ok" and h.blocking == 0 and h.likely == 0


def test_unreadable_settings_are_unknown_never_ok() -> None:
    h = assess(report(finding("x", "ok"), settings_readable=False, settings_reason="Heroic's settings file could not be read"))
    assert h == Health("unknown", 0, 0, "Heroic's settings file could not be read")
    assert assess(report(settings_readable=False)).headline == "Could not check"


def test_a_log_finding_from_before_the_last_fix_does_not_count() -> None:
    log_only = report(finding("log-rule", "blocking", from_log=True), log_modified_at=1_000.0)
    assert assess(log_only).state == "attention"
    assert assess(log_only, last_fix=BEFORE_LOG).state == "attention"  # the log is newer than the fix
    assert assess(log_only, last_fix=AFTER_LOG) == Health("unknown", 0, 0, "Not run since the last fix")
    both = report(finding("log-rule", "blocking", from_log=True), finding("w", "likely"), log_modified_at=1_000.0)
    assert assess(both, last_fix=AFTER_LOG) == Health("look", 0, 1, "Worth a look: Title w")
    # Without a log there is nothing to be out of date.
    assert assess(report(finding("w", "blocking")), last_fix=AFTER_LOG).state == "attention"


def test_key() -> None:
    assert key(GameRef("heroic", "Fancy")) == "heroic:Fancy"


def test_last_fix_time(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    assert health.last_fix_time(GameRef("steam", "100")) is None
    snap = snapshots.record("100", "A fix", "f", GameState("a", ""), GameState("b", ""))
    assert health.last_fix_time(GameRef("steam", "100")) == datetime.fromisoformat(snap.taken_at)
    assert health.last_fix_time(GameRef("shortcut", "100")) is None
    assert health.last_fix_time(GameRef("lutris", "100")) is None


# --- scan ---------------------------------------------------------------------------------------------


def test_scan_goes_on_after_a_game_that_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    def collect(ref: GameRef, _machine: Machine) -> Report:
        if ref.app_id == "2":
            raise RuntimeError("broken")
        return report(finding("x", "likely"), app_id=ref.app_id)

    monkeypatch.setattr(diagnose, "collect_game", collect)
    monkeypatch.setattr(health, "last_fix_time", lambda _ref: None)
    seen: list[tuple[str, Health]] = []
    done = scan([GameRef("steam", "1"), GameRef("steam", "2"), GameRef("steam", "3")], machine=Machine(),
                on_result=lambda k, h: seen.append((k, h)))
    assert done == 3
    assert [k for k, _ in seen] == ["steam:1", "steam:2", "steam:3"]
    assert seen[1][1] == Health("unknown", 0, 0, "Could not check")
    assert seen[2][1].state == "look"


def test_scan_stops_early(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(diagnose, "collect_game", lambda ref, _m: report(app_id=ref.app_id))
    monkeypatch.setattr(health, "last_fix_time", lambda _ref: None)
    seen: list[str] = []
    done = scan([GameRef("steam", str(i)) for i in range(5)], machine=Machine(),
                on_result=lambda k, _h: seen.append(k), should_stop=lambda: len(seen) >= 2)
    assert done == 2 and seen == ["steam:0", "steam:1"]


def test_scan_gathers_the_machine_once(monkeypatch: pytest.MonkeyPatch) -> None:
    gathered: list[int] = []

    def gather(**_kw: object) -> Machine:
        gathered.append(1)
        return Machine()

    monkeypatch.setattr(diagnose, "gather_machine", gather)
    monkeypatch.setattr(diagnose, "collect_game", lambda ref, _m: report(app_id=ref.app_id))
    monkeypatch.setattr(health, "last_fix_time", lambda _ref: None)
    scan([GameRef("steam", "1"), GameRef("steam", "2")], on_result=lambda _k, _h: None)
    assert gathered == [1]


# --- what a scan costs per game ---------------------------------------------------------------------------


@pytest.fixture
def library(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[GameRef]:
    """A small library of every kind under tmp_path: two Steam games, a shortcut, a Heroic and a Lutris game."""
    home = tmp_path / "home"
    root = tmp_path / "steam"
    (root / "steamapps").mkdir(parents=True)
    (root / "config").mkdir()
    (root / "userdata" / "12345" / "config").mkdir(parents=True)
    apps = {"100": {"LaunchOptions": "gamemoderun %command%"}, "200": {"LaunchOptions": "PROTON_LOG=1 %command%"}}
    (root / "userdata" / "12345" / "config" / "localconfig.vdf").write_text(
        vdf.dumps({"UserLocalConfigStore": {"Software": {"Valve": {"Steam": {"apps": apps}}}}}), encoding="utf-8")
    mapping = {"100": {"name": "GE-Proton9-20", "config": "", "priority": "250"}}
    (root / "config" / "config.vdf").write_text(
        vdf.dumps({"InstallConfigStore": {"Software": {"Valve": {"Steam": {"CompatToolMapping": mapping}}}}}),
        encoding="utf-8")
    (root / "steamapps" / "libraryfolders.vdf").write_text(
        vdf.dumps({"libraryfolders": {"0": {"path": str(root)}}}), encoding="utf-8")
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "steam-200.log").write_text("0024:err:module:import_dll could not load kernel32.dll\n", encoding="utf-8")
    games = []
    for name in ("a", "b", "c", "d"):
        folder = tmp_path / "games" / name
        folder.mkdir(parents=True)
        (folder / "game.exe").write_bytes(b"MZ")
        games.append(folder)

    heroic_root = tmp_path / "heroic"
    (heroic_root / "GamesConfig").mkdir(parents=True)
    (heroic_root / "GamesConfig" / "Fancy.json").write_text(json.dumps({"Fancy": {
        "wineVersion": {"bin": str(tmp_path / "builds" / "proton"), "name": "GE-Proton9-20", "type": "proton"},
        "wrapperOptions": [{"exe": "gamemoderun", "args": ""}, {"exe": "strace", "args": ""}],
    }}), encoding="utf-8")

    data = tmp_path / "lutris"
    (data / "games").mkdir(parents=True)
    (data / "games" / "slug-1.yml").write_text(f"game:\n  exe: {games[3] / 'game.exe'}\n", encoding="utf-8")
    lutris_game = LutrisGame("slug", "", games[3], None, runner="wine", directory=str(games[3]),
                             config_path=data / "games" / "slug-1.yml",
                             install=LutrisInstall(data_dir=data, config_dir=data))

    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PROTON_LOG_DIR", str(logs))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_DATA_DIRS", "")
    monkeypatch.setattr(steam, "STEAM_ROOTS", [root])
    steam.invalidate_discovery_cache()
    monkeypatch.setattr(heroic, "HEROIC_ROOTS", [heroic_root])
    monkeypatch.setattr(lutris, "LUTRIS_ROOTS", [])
    monkeypatch.setattr(lutris, "UMU_SYSTEM_DIRS", (tmp_path / "sys-share",))
    monkeypatch.setattr(host, "in_flatpak", lambda: False)
    monkeypatch.setattr(gpu, "get_gpu_info", list)
    monkeypatch.setattr(tool_check, "is_tool_available", lambda _name: False)
    yield [
        GameRef("steam", "100", install_path=str(games[0])),
        GameRef("steam", "200", install_path=str(games[1])),
        GameRef("shortcut", "3000000000", install_path=str(games[2]), shortcut_options="mangohud %command%"),
        GameRef("heroic", "Fancy", install_path=str(games[2]), store="epic"),
        GameRef("lutris", "slug", lutris=lutris_game),
    ]
    steam.invalidate_discovery_cache()


def test_after_gather_a_scan_starts_no_process_and_parses_no_vdf(
    library: list[GameRef], monkeypatch: pytest.MonkeyPatch,
) -> None:
    def benign(argv: list[str], **_kw: object) -> subprocess.CompletedProcess:
        return subprocess.CompletedProcess(argv, 1, "", "")

    machine = diagnose.gather_machine(run=benign)
    assert machine.launch_options is not None and machine.compat_tools is not None

    def no_process(*args: object, **_kw: object) -> None:
        pytest.fail(f"a process was started while checking a game: {args!r}")

    for target, name in ((subprocess, "run"), (subprocess, "Popen"), (subprocess, "check_output"),
                         (host, "host_run"), (system_checks, "host_run"), (heroic_log, "host_run"),
                         (tool_check, "host_run"), (gpu, "host_run")):
        monkeypatch.setattr(target, name, no_process)
    parsed: list[str] = []
    real_load, real_loads = vdf.load, vdf.loads

    def counting_load(*args: Any, **kw: Any) -> Any:
        parsed.append("load")
        return real_load(*args, **kw)

    def counting_loads(*args: Any, **kw: Any) -> Any:
        parsed.append("loads")
        return real_loads(*args, **kw)

    monkeypatch.setattr(vdf, "load", counting_load)
    monkeypatch.setattr(vdf, "loads", counting_loads)

    results: dict[str, Health] = {}
    assert scan(library, machine=machine, on_result=results.__setitem__) == len(library)
    assert parsed == []
    assert set(results) == {"steam:100", "steam:200", "shortcut:3000000000", "heroic:Fancy", "lutris:slug"}
    assert not any(h.headline == "Could not check" for h in results.values()), results
    # The Steam game whose launch options run a GameMode that is not installed cannot start.
    assert results["steam:100"].state == "attention"


def test_gather_machine_reads_the_lutris_install_once(library: list[GameRef], monkeypatch: pytest.MonkeyPatch) -> None:
    assert diagnose.gather_machine().lutris_flatpak is None
    calls: list[int] = []
    install = LutrisInstall(data_dir=Path("/x"), config_dir=Path("/x"), flatpak=True)
    monkeypatch.setattr(lutris, "find_install", lambda: calls.append(1) or install)
    machine = diagnose.gather_machine()
    assert machine.lutris_flatpak is True and calls == [1]
    diagnose.pc_checks(machine)
    diagnose.pc_checks(machine)
    assert calls == [1]
