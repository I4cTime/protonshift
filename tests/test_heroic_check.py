"""check_heroic: findings for a Heroic game from its settings, Qt-free and disk-light."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from protonshift.core.fix_pack import Action
from protonshift.core.heroic_check import check_heroic
from protonshift.core.heroic_config import HeroicLaunchSettings, HeroicWine


def _exe(path: Path) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("", encoding="utf-8")
    return str(path)


@pytest.fixture
def builds(tmp_path: Path) -> dict[str, HeroicWine]:
    return {
        "proton": HeroicWine("GE", _exe(tmp_path / "ge" / "proton"), "proton"),
        "wine": HeroicWine("W", _exe(tmp_path / "w" / "bin" / "wine"), "wine",
                           wineserver=_exe(tmp_path / "w" / "bin" / "wineserver")),
        "gone": HeroicWine("Old", str(tmp_path / "old" / "proton"), "proton"),
    }


@pytest.fixture
def install(tmp_path: Path) -> Path:
    p = tmp_path / "Games" / "G"
    p.mkdir(parents=True)
    return p


def _settings(**over: Any) -> HeroicLaunchSettings:
    base = HeroicLaunchSettings(
        env=(), wrappers=(), launcher_args="", wine=None, own_wine=False, default_wine=None,
        verbose_logs=True, use_game_mode=False, show_mangohud=False, target_exe="", wine_prefix="",
        exists=True,
    )
    return replace(base, **over)


def _run(settings: HeroicLaunchSettings | None, install: Path | None, *, native: bool = False,
         flatpak: bool = False, tools: set[str] = frozenset()) -> dict[str, dict[str, Any]]:
    found = check_heroic(settings=settings, install_path=install, is_native=native, flatpak=flatpak,
                         tool_exists=lambda name: name in tools)
    ids = [f["id"] for f in found]
    assert len(ids) == len(set(ids)), ids
    for f in found:
        assert f["id"].startswith("heroic-")
        assert f["level"] in {"error", "warn", "info", "ok"}
        if f["level"] == "info" and "unchecked" in f["id"]:
            assert f["title"].startswith("Could not check")
        for text in (f["title"], f["detail"], f["fix"]):
            assert "\u2014" not in text and "\u2013" not in text
    levels = [f["level"] for f in found]
    order = {"error": 0, "warn": 1, "info": 2, "ok": 3}
    assert levels == sorted(levels, key=order.__getitem__)
    return {f["id"]: f for f in found}


# --- install folder ----------------------------------------------------------------


def test_install_ok(install: Path) -> None:
    assert _run(_settings(), install)["heroic-install-ok"]["level"] == "ok"


def test_install_missing() -> None:
    out = _run(_settings(), Path("/nonexistent/game/folder"))
    assert out["heroic-install-missing"]["level"] == "error"
    assert "heroic-install-ok" not in out


def test_unknown_install_folder_is_could_not_check() -> None:
    # A game Heroic records no folder for is not a game whose folder went missing.
    out = _run(_settings(), None)
    f = out["heroic-install-unchecked"]
    assert f["level"] == "info" and f["title"] == "Could not check the game's folder"
    assert "heroic-install-missing" not in out and "heroic-install-ok" not in out
    assert not any(x["level"] == "error" for x in out.values())


def test_browser_app_is_not_covered() -> None:
    found = check_heroic(settings=_settings(), install_path=None, is_native=False, flatpak=False,
                         tool_exists=lambda _n: False, platform="browser")
    assert [(f["id"], f["level"]) for f in found] == [("heroic-not-covered", "info")]


# --- settings unreadable --------------------------------------------------------------


def test_unreadable_settings_is_could_not_check(install: Path) -> None:
    out = _run(None, install)
    f = out["heroic-settings-unreadable"]
    assert f["level"] == "info" and f["title"].startswith("Could not check")
    assert set(out) == {"heroic-install-ok", "heroic-settings-unreadable"}


# --- Wine / Proton build ----------------------------------------------------------------


@pytest.mark.parametrize("kind", ["proton", "wine"])
def test_build_ok(install: Path, builds: dict, kind: str) -> None:
    out = _run(_settings(wine=builds[kind], own_wine=True), install)
    assert out["heroic-wine-ok"]["level"] == "ok"


def test_wine_build_without_wineserver_is_gone(install: Path, builds: dict, tmp_path: Path) -> None:
    broken = replace(builds["wine"], wineserver=str(tmp_path / "w" / "bin" / "nope"))
    out = _run(_settings(wine=broken, own_wine=True), install)
    assert "heroic-wine-ok" not in out
    assert out["heroic-wine-gone-no-default"]["level"] == "warn"


def test_wine_build_without_wineserver_is_incomplete_not_gone(install: Path, builds: dict) -> None:
    incomplete = replace(builds["wine"], wineserver="")
    out = _run(_settings(wine=incomplete, own_wine=True, default_wine=builds["proton"]), install)
    f = out["heroic-wine-incomplete"]
    assert f["level"] == "warn" and "incomplete" in f["title"]
    assert "choose the build again" in f["fix"].lower()
    assert f["actions"] == ()  # the one-click fix would remove a build that is there
    assert "heroic-wine-gone" not in out and "heroic-wine-ok" not in out


def test_wine_build_without_wineserver_or_program_is_gone(install: Path, builds: dict, tmp_path: Path) -> None:
    out = _run(_settings(wine=HeroicWine("Old", str(tmp_path / "x" / "wine"), "wine"), own_wine=True), install)
    assert "heroic-wine-incomplete" not in out
    assert out["heroic-wine-gone-no-default"]["level"] == "warn"


def test_own_build_gone_default_valid(install: Path, builds: dict) -> None:
    out = _run(_settings(wine=builds["gone"], own_wine=True, default_wine=builds["proton"]), install)
    f = out["heroic-wine-gone"]
    assert f["level"] == "warn"
    assert f["actions"] == (Action("default_proton"),)
    assert "GE" in f["fix"]


@pytest.mark.parametrize("default", [None, "gone"])
def test_own_build_gone_no_valid_default(install: Path, builds: dict, default: str | None) -> None:
    out = _run(_settings(wine=builds["gone"], own_wine=True,
                         default_wine=builds[default] if default else None), install)
    f = out["heroic-wine-gone-no-default"]
    assert f["level"] == "warn" and f["actions"] == () and f["fix"]
    assert "heroic-wine-gone" not in out


def test_default_build_gone(install: Path, builds: dict) -> None:
    out = _run(_settings(wine=builds["gone"], own_wine=False, default_wine=builds["gone"]), install)
    f = out["heroic-wine-default-gone"]
    assert f["level"] == "warn" and f["actions"] == ()


def test_no_build_named_is_could_not_check(install: Path) -> None:
    f = _run(_settings(wine=None), install)["heroic-wine-unknown"]
    assert f["level"] == "info" and f["title"].startswith("Could not check")


@pytest.mark.parametrize("path", ["/usr/share/steam/compatibilitytools.d/x/proton", "/app/bin/wine"])
def test_flatpak_build_in_sandbox_is_could_not_check(install: Path, path: str) -> None:
    out = _run(_settings(wine=HeroicWine("X", path, "proton"), own_wine=True), install, flatpak=True)
    assert out["heroic-wine-unchecked"]["level"] == "info"
    assert not {"heroic-wine-ok", "heroic-wine-gone", "heroic-wine-gone-no-default"} & set(out)


def test_flatpak_build_outside_the_sandbox_is_checked(install: Path, builds: dict) -> None:
    out = _run(_settings(wine=builds["gone"], own_wine=True, default_wine=builds["proton"]), install,
               flatpak=True)
    assert "heroic-wine-gone" in out


def test_flatpak_default_in_sandbox_gives_no_action(install: Path, builds: dict) -> None:
    out = _run(_settings(wine=builds["gone"], own_wine=True,
                         default_wine=HeroicWine("S", "/usr/lib/wine/bin/wine", "proton")), install, flatpak=True)
    assert "heroic-wine-gone-no-default" in out


def test_native_game_gets_no_wine_checks(install: Path, builds: dict) -> None:
    out = _run(_settings(wine=builds["gone"], own_wine=True), install, native=True)
    assert not [i for i in out if i.startswith("heroic-wine")]
    out = _run(_settings(wine=None), install, native=True)
    assert not [i for i in out if i.startswith("heroic-wine")]


# --- wrappers -----------------------------------------------------------------------


def test_wrappers_ok(install: Path, tmp_path: Path) -> None:
    exe = _exe(tmp_path / "bin" / "mywrap")
    out = _run(_settings(wrappers=(("strace", "-f"), (exe, ""))), install, tools={"strace"})
    f = out["heroic-wrappers-ok"]
    assert f["level"] == "ok" and "strace" in f["detail"] and "mywrap" in f["detail"]


def test_no_wrappers_no_row(install: Path) -> None:
    assert not [i for i in _run(_settings(), install) if "wrapper" in i]


def test_bare_wrapper_missing(install: Path) -> None:
    out = _run(_settings(wrappers=(("obs-gamecapture", ""),)), install)
    f = out["heroic-wrapper-missing-obs-gamecapture"]
    assert f["level"] == "error"
    assert f["actions"] == (Action("remove_word", value="obs-gamecapture"),)
    assert "heroic-wrappers-ok" not in out


def test_absolute_wrapper_missing(install: Path, tmp_path: Path) -> None:
    out = _run(_settings(wrappers=((str(tmp_path / "gone" / "wrap.sh"), "-x"),)), install)
    f = out["heroic-wrapper-missing-wrap.sh"]
    assert f["level"] == "error" and f["actions"] == (Action("remove_word", value="wrap.sh"),)


def test_wrapper_with_odd_name_gets_no_action(install: Path, tmp_path: Path) -> None:
    out = _run(_settings(wrappers=((str(tmp_path / "my wrapper"), ""),)), install)
    f = out["heroic-wrapper-missing-1"]
    assert f["level"] == "error" and f["actions"] == ()


def test_empty_wrapper_is_skipped(install: Path) -> None:
    assert not [i for i in _run(_settings(wrappers=(("", "-a"),)), install) if "wrapper" in i]


def test_relative_wrapper_is_could_not_check(install: Path) -> None:
    out = _run(_settings(wrappers=(("./wrap", ""),)), install)
    assert out["heroic-wrapper-unchecked-wrap"]["level"] == "info"


def test_flatpak_bare_wrapper_is_could_not_check(install: Path) -> None:
    out = _run(_settings(wrappers=(("strace", ""),)), install, flatpak=True, tools=set())
    assert out["heroic-wrapper-unchecked-strace"]["level"] == "info"
    assert "heroic-wrapper-missing-strace" not in out


def test_flatpak_sandbox_wrapper_is_could_not_check(install: Path) -> None:
    out = _run(_settings(wrappers=(("/app/bin/thing", ""),)), install, flatpak=True)
    assert "heroic-wrapper-unchecked-thing" in out


def test_flatpak_wrapper_in_home_is_checked(install: Path, tmp_path: Path) -> None:
    out = _run(_settings(wrappers=((str(tmp_path / "nope"), ""),)), install, flatpak=True)
    assert out["heroic-wrapper-missing-nope"]["level"] == "error"


def test_native_game_still_checks_wrappers(install: Path) -> None:
    assert "heroic-wrapper-missing-strace" in _run(_settings(wrappers=(("strace", ""),)), install, native=True)


# --- GameMode and MangoHud -------------------------------------------------------------


def test_game_mode_missing(install: Path) -> None:
    f = _run(_settings(use_game_mode=True), install)["heroic-gamemode-missing"]
    assert f["level"] == "error" and f["actions"] == ()


def test_game_mode_ok(install: Path) -> None:
    out = _run(_settings(use_game_mode=True), install, tools={"gamemoderun"})
    assert out["heroic-gamemode-ok"]["level"] == "ok"


def test_game_mode_off_no_row(install: Path) -> None:
    assert not [i for i in _run(_settings(use_game_mode=False), install) if "gamemode" in i]


def test_game_mode_under_flatpak_is_not_reported(install: Path) -> None:
    # Heroic's Flatpak ships its own gamemoderun.
    assert not [i for i in _run(_settings(use_game_mode=True), install, flatpak=True) if "gamemode" in i]


def test_mangohud_missing(install: Path) -> None:
    out = _run(_settings(show_mangohud=True), install, native=True)
    assert out["heroic-mangohud-missing"]["level"] == "error"


def test_mangohud_ok(install: Path) -> None:
    assert _run(_settings(show_mangohud=True), install, tools={"mangohud"})["heroic-mangohud-ok"]["level"] == "ok"


def test_mangohud_under_flatpak_is_could_not_check(install: Path) -> None:
    out = _run(_settings(show_mangohud=True), install, flatpak=True, tools={"mangohud"})
    assert out["heroic-mangohud-unchecked"]["level"] == "info"


def test_mangohud_off_no_row(install: Path) -> None:
    assert not [i for i in _run(_settings(), install) if "mangohud" in i]


# --- verbose logs ---------------------------------------------------------------------


def test_verbose_logs_off(install: Path) -> None:
    out = _run(_settings(verbose_logs=False), install)
    f = out["heroic-verbose-logs-off"]
    assert f["level"] == "info" and "verbose logs" in f["fix"]
    assert "heroic-verbose-logs-on" not in out


def test_verbose_logs_on(install: Path) -> None:
    out = _run(_settings(verbose_logs=True), install)
    assert out["heroic-verbose-logs-on"]["level"] == "ok"
    assert "heroic-verbose-logs-off" not in out


def test_actions_are_only_heroic_types(install: Path, builds: dict) -> None:
    out = _run(_settings(wine=builds["gone"], own_wine=True, default_wine=builds["proton"],
                         wrappers=(("nope", ""),), use_game_mode=True, show_mangohud=True,
                         verbose_logs=False), install)
    allowed = {"env", "unset_env", "game_arg", "remove_word", "default_proton", "manual"}
    assert all(a.type in allowed for f in out.values() for a in f["actions"])


# --- path_state: there, gone, cannot tell ------------------------------------------------------


def _states(found: dict[Path, bool | None]):  # type: ignore[no-untyped-def]
    return lambda path: found.get(Path(path), False)


def _with(settings: HeroicLaunchSettings, install: Path, path_state) -> dict[str, dict[str, Any]]:  # type: ignore[no-untyped-def]
    found = check_heroic(settings=settings, install_path=install, is_native=False, flatpak=False,
                         tool_exists=lambda _n: True, path_state=path_state)
    return {f["id"]: f for f in found}


@pytest.mark.parametrize(("state", "expected"), [
    (True, "heroic-wine-ok"), (False, "heroic-wine-gone-no-default"), (None, "heroic-wine-unchecked")])
def test_path_state_decides_the_build(install: Path, state: bool | None, expected: str) -> None:
    wine = HeroicWine("Sys", "/usr/bin/proton", "proton")
    out = _with(_settings(wine=wine, own_wine=True), install, _states({install: True, Path(wine.bin): state}))
    assert expected in out
    assert not any(i.startswith("heroic-wine-gone") for i in out) or state is False


def test_a_default_that_cannot_be_told_offers_no_action(install: Path) -> None:
    wine = HeroicWine("Old", "/gone/proton", "proton")
    default = HeroicWine("Def", "/hidden/proton", "proton")
    out = _with(_settings(wine=wine, own_wine=True, default_wine=default), install,
                _states({install: True, Path(wine.bin): False, Path(default.bin): None}))
    assert out["heroic-wine-gone"]["actions"] == () and "heroic-wine-gone-no-default" not in out


@pytest.mark.parametrize(("state", "expected"), [
    (True, "heroic-wrappers-ok"), (False, "heroic-wrapper-missing-strace"),
    (None, "heroic-wrapper-unchecked-strace")])
def test_path_state_decides_the_wrapper(install: Path, state: bool | None, expected: str) -> None:
    out = _with(_settings(wrappers=(("/opt/strace", ""),)), install, _states({install: True, Path("/opt/strace"): state}))
    assert expected in out


@pytest.mark.parametrize(("state", "expected"), [
    (True, "heroic-install-ok"), (False, "heroic-install-missing"), (None, "heroic-install-unchecked")])
def test_path_state_decides_the_install_folder(install: Path, state: bool | None, expected: str) -> None:
    assert expected in _with(_settings(), install, _states({install: state}))
