"""Launch check for a Heroic game: what in its settings stops it or gets in the way.

``check_heroic`` is pure in the style of ``launch_check.check_launch``: it is
handed the game's settings (``heroic_config.read_launch_settings``) and what
it needs to know about the machine, and returns findings built with
``launch_check.finding``. The only disk access is testing whether paths it
was given exist.

Each finding below follows what upstream Heroic does (HeroicGamesLauncher at
2f5a44f42d46a5ce5be7977725321dd0dedf3d65):

- install folder gone: ``storeManagers/gog/games.ts`` ``launch`` refuses to
  start ("appears to be deleted").
- build gone: ``utils.ts`` ``checkWineBeforeLaunch`` asks to switch to the
  default build when that one is valid, otherwise offers another build it
  finds or downloads one. The game does not start on the build it is set
  to, but Heroic offers a way out, so these are warnings. ``launcher.ts``
  ``validWine``: a build is valid when its program exists, and for a
  ``wine`` build its ``wineserver`` too.
- wrapper gone: ``launcher.ts`` ``setupWrappers`` puts the wrapper first on
  the command line with no check, and the command is started without a
  shell, so a missing program means nothing starts.
- GameMode or MangoHud switched on but not installed: ``launcher.ts``
  ``prepareLaunch`` aborts the launch ("could not be found on $PATH"),
  for native games as well.
- verbose logs off: the launch log then says logs are disabled and holds
  none of the game's output.

Every test of whether a build, wrapper or folder is there goes through
``path_state`` (True there, False gone, None cannot tell). The default
tests the path as given; Diagnose passes one that knows ProtonShift's own
Flatpak, where a host path may be out of sight. None always becomes
"could not check", never "gone".
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .fix_pack import Action
from .heroic_config import HeroicLaunchSettings, HeroicWine
from .launch_check import finding

_WORD_RE = re.compile(r"^[A-Za-z0-9_.-]{1,40}$")

# Folders that Heroic's Flatpak sees from its own runtime, not the host's.
_SANDBOX_PREFIXES = ("/usr", "/app", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/etc")

_VERBOSE_WHERE = "In Heroic, open the game's settings, Advanced tab, and turn on Enable verbose logs."

PathState = Callable[[Path], "bool | None"]


def exists_state(path: Path) -> bool | None:
    """The default ``path_state``: whether ``path`` exists as given; None when that cannot be read."""
    try:
        return path.exists()
    except (OSError, ValueError):
        return None


def covered(platform: str) -> bool:
    """Whether Diagnose checks Heroic games on this platform (a browser app is not a program)."""
    return platform != "browser"


def _in_sandbox(path: str) -> bool:
    return any(path == p or path.startswith(p + "/") for p in _SANDBOX_PREFIXES)


def _wine_checkable(wine: HeroicWine, flatpak: bool) -> bool:
    if not flatpak:
        return True
    return not any(_in_sandbox(p) for p in (wine.bin, wine.wineserver) if p)


def _wine_valid(wine: HeroicWine, path_state: PathState) -> bool | None:
    """``validWine`` upstream: the program exists, and for Wine its wineserver. None when it can't be told."""
    needed = [wine.bin, wine.wineserver] if wine.type == "wine" else [wine.bin]
    if not all(needed):
        return False
    states = [path_state(Path(p)) for p in needed]
    if False in states:
        return False
    return None if None in states else True


def _kind(wine: HeroicWine) -> str:
    return "Proton" if wine.type == "proton" else "Wine"


def _check_wine(settings: HeroicLaunchSettings, flatpak: bool, path_state: PathState) -> list[dict[str, Any]]:
    wine = settings.wine
    if wine is None:
        return [finding(
            "info", "Could not check the Wine or Proton build",
            "No build is named in this game's settings or in Heroic's defaults. "
            "Heroic picks one itself when the game starts.",
            id="heroic-wine-unknown",
        )]
    kind = _kind(wine)
    if not _wine_checkable(wine, flatpak):
        return [finding(
            "info", f"Could not check the {kind} build: {wine.name}",
            "Heroic runs as a Flatpak and this build sits inside its sandbox, "
            "where ProtonShift cannot look.",
            id="heroic-wine-unchecked",
        )]
    if wine.type == "wine" and wine.bin and not wine.wineserver and path_state(Path(wine.bin)) is True:
        # Chosen without its wineserver (an older ProtonShift did this): not gone, so
        # the fix that swaps in the default build would remove a build that is there.
        whose = "The game's" if settings.own_wine else "Heroic's default"
        where = "in the game's settings in Heroic" if settings.own_wine else "in Heroic's settings"
        return [finding(
            "warn", f"{whose} {kind} build is incomplete: {wine.name}",
            "The build is installed, but the entry Heroic holds for it records no wineserver. Heroic only "
            "counts a Wine build as installed when its wineserver is recorded and exists, so it treats this "
            "one as not installed: it tries its default build instead, and does not start the game if "
            "that is not usable either.",
            f"Choose the build again {where}.",
            id="heroic-wine-incomplete",
        )]
    valid = _wine_valid(wine, path_state)
    if valid is None:
        return [finding(
            "info", f"Could not check the {kind} build: {wine.name}",
            "ProtonShift cannot see the folder this build is in from where it runs, so it cannot tell "
            "whether the build is still there.",
            id="heroic-wine-unchecked",
        )]
    if valid:
        return [finding("ok", f"{kind} build is installed: {wine.name}", id="heroic-wine-ok")]

    default = settings.default_wine
    default_state: bool | None = False
    if default is not None and default.bin != wine.bin:
        default_state = _wine_valid(default, path_state) if _wine_checkable(default, flatpak) else False
    default_ok = default_state is True
    if not settings.own_wine:
        return [finding(
            "warn", f"Heroic's default {kind} build is gone: {wine.name}",
            "This game uses Heroic's default build, which is no longer installed. When you start "
            "the game, Heroic offers another build it finds or tries to download one.",
            "In Heroic, open Settings and pick an installed build as the default, "
            "or pick one in this game's settings.",
            id="heroic-wine-default-gone",
        )]
    if default_state is None:
        return [finding(
            "warn", f"The game's {kind} build is gone: {wine.name}",
            "It is still chosen for this game but is no longer installed. When you start the game, "
            "Heroic offers another build it finds or tries to download one.",
            "In Heroic, open the game's settings and pick an installed Wine or Proton build.",
            id="heroic-wine-gone",
        )]
    if default_ok and default is not None:
        return [finding(
            "warn", f"The game's {kind} build is gone: {wine.name}",
            f"It is still chosen for this game but is no longer installed. When you start the game, "
            f"Heroic asks whether to switch to its default build ({default.name}).",
            f"Let this game use Heroic's default build ({default.name}), "
            "or pick another one in the game's settings in Heroic.",
            id="heroic-wine-gone",
            actions=(Action("default_proton"),),
        )]
    return [finding(
        "warn", f"The game's {kind} build is gone: {wine.name}",
        "It is still chosen for this game but is no longer installed, and Heroic's default build "
        "is not usable either. When you start the game, Heroic offers another build it finds "
        "or tries to download one.",
        "In Heroic, open the game's settings and pick an installed Wine or Proton build.",
        id="heroic-wine-gone-no-default",
    )]


def _check_wrappers(
    settings: HeroicLaunchSettings, flatpak: bool, tool_exists: Callable[[str], bool], path_state: PathState,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    found: list[str] = []
    for index, (exe, _args) in enumerate(settings.wrappers):
        exe = exe.strip()
        if not exe:
            continue  # Heroic drops an empty entry
        name = exe.rsplit("/", 1)[-1]
        word_ok = bool(_WORD_RE.match(name))
        suffix = name.lower() if word_ok else str(index + 1)
        if exe.startswith("/"):
            if flatpak and _in_sandbox(exe):
                state = None
            else:
                state = path_state(Path(exe))
        elif "/" in exe:
            state = None  # relative to a folder that depends on the store
        else:
            state = None if flatpak else tool_exists(exe)
        if state is None:
            out.append(finding(
                "info", f"Could not check the wrapper {name}",
                "Heroic starts the game through this program, but where it would find it "
                "cannot be seen from here"
                + (" (Heroic runs as a Flatpak)." if flatpak else "."),
                id=f"heroic-wrapper-unchecked-{suffix}",
            ))
        elif state:
            found.append(name)
        else:
            out.append(finding(
                "error", f"The wrapper {name} isn't installed",
                f"Heroic starts the game through `{exe}`, which wasn't found, "
                "so the game does not start at all.",
                f"Install {name}, or remove it from Wrappers in the game's settings in Heroic.",
                id=f"heroic-wrapper-missing-{suffix}",
                actions=(Action("remove_word", value=name),) if word_ok else (),
            ))
    if found:
        out.append(finding("ok", "Wrappers are installed", ", ".join(found), id="heroic-wrappers-ok"))
    return out


def _check_tools(
    settings: HeroicLaunchSettings, flatpak: bool, tool_exists: Callable[[str], bool]
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    # Heroic's Flatpak ships its own gamemoderun, so it is always found there.
    if settings.use_game_mode and not flatpak:
        if tool_exists("gamemoderun"):
            out.append(finding("ok", "GameMode is installed", id="heroic-gamemode-ok"))
        else:
            out.append(finding(
                "error", "GameMode is on in Heroic but isn't installed",
                "Heroic stops the launch when GameMode is switched on and gamemoderun "
                "is not found, so the game does not start.",
                "Install GameMode from your package manager, or turn GameMode off "
                "in the game's settings in Heroic.",
                id="heroic-gamemode-missing",
            ))
    if settings.show_mangohud:
        if flatpak:
            out.append(finding(
                "info", "Could not check MangoHud",
                "Heroic runs as a Flatpak and needs the MangoHud Flatpak extension, "
                "which cannot be seen from here.",
                id="heroic-mangohud-unchecked",
            ))
        elif tool_exists("mangohud"):
            out.append(finding("ok", "MangoHud is installed", id="heroic-mangohud-ok"))
        else:
            out.append(finding(
                "error", "MangoHud is on in Heroic but isn't installed",
                "Heroic stops the launch when MangoHud is switched on and mangohud "
                "is not found, so the game does not start.",
                "Install MangoHud from your package manager, or turn MangoHud off "
                "in the game's settings in Heroic.",
                id="heroic-mangohud-missing",
            ))
    return out


def check_heroic(
    *,
    settings: HeroicLaunchSettings | None,
    install_path: Path | None,
    is_native: bool,
    flatpak: bool,
    tool_exists: Callable[[str], bool],
    path_state: PathState = exists_state,
    platform: str = "",
) -> list[dict[str, Any]]:
    """All findings for one Heroic game, most serious first.

    ``platform`` is the library's word for the game's platform ("windows",
    "linux", "mac", "browser" or ""); a browser app is not a program Heroic
    starts, so it gets one "not covered" finding and no other check.

    ``settings`` is None when they could not be read; ``flatpak`` is True
    when the game's Heroic is the Flatpak (its programs and Wine builds then
    live partly inside a sandbox ProtonShift cannot see); ``tool_exists``
    tells whether a command is on the host's PATH; ``path_state`` whether a
    path is there (see the module docstring).
    """
    if not covered(platform):
        return [finding(
            "info", "Diagnose doesn't check this kind of Heroic game",
            "This is a browser app: Heroic opens a web page for it, with no game files, "
            "Wine build or wrappers to check. Look in Heroic itself for what is wrong.",
            id="heroic-not-covered",
        )]

    out: list[dict[str, Any]] = []

    if install_path is None:
        # Heroic records no folder for some games (a browser app, a program
        # added without one): that is not a folder that went missing.
        out.append(finding(
            "info", "Could not check the game's folder",
            "Heroic does not record a folder for this game, so ProtonShift cannot tell "
            "whether its files are there.",
            id="heroic-install-unchecked",
        ))
    else:
        install_state = path_state(install_path)
        if install_state is True and path_state is exists_state:
            install_state = install_path.is_dir()  # a file is not the folder
        if install_state is None:
            out.append(finding(
                "info", "Could not check the game's folder",
                f"ProtonShift cannot see {install_path} from where it runs, so it cannot tell whether the "
                "game's files are there.",
                id="heroic-install-unchecked",
            ))
        elif not install_state:
            out.append(finding(
                "error", "The install folder is missing", str(install_path),
                "In Heroic, verify or repair the game, or reinstall it.",
                id="heroic-install-missing",
            ))
        else:
            out.append(finding("ok", "Game files are present", str(install_path), id="heroic-install-ok"))

    if settings is None:
        out.append(finding(
            "info", "Could not check the game's Heroic settings",
            "Its settings file in Heroic's GamesConfig folder, or Heroic's config.json, "
            "could not be read or holds something unexpected.",
            "If one of these files was edited by hand, undo that edit.",
            id="heroic-settings-unreadable",
        ))
    else:
        if not is_native:
            out.extend(_check_wine(settings, flatpak, path_state))
        out.extend(_check_wrappers(settings, flatpak, tool_exists, path_state))
        out.extend(_check_tools(settings, flatpak, tool_exists))
        if settings.verbose_logs:
            out.append(finding("ok", "Verbose logs are on",
                               "Heroic keeps the game's output from its last run.",
                               id="heroic-verbose-logs-on"))
        else:
            out.append(finding(
                "info", "Verbose logs are off",
                "Heroic then keeps none of the game's output, so Diagnose can only check "
                "the settings, not what went wrong while the game ran.",
                _VERBOSE_WHERE,
                id="heroic-verbose-logs-off",
            ))

    order = {"error": 0, "warn": 1, "info": 2, "ok": 3}
    out.sort(key=lambda f: order.get(f["level"], 4))
    return out
