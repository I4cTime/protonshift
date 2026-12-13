"""Diagnose for a Lutris game: its settings as Lutris would see them, as findings.

``check_lutris`` is pure in the way ``launch_check.check_launch`` is: it is
handed the game, its merged settings and how to test for a tool, and returns
findings built with ``launch_check.finding``. It only tests whether paths it
derives from those inputs exist. It writes nothing: no finding has an action,
and each ``fix`` says where in Lutris to change the setting.

Lutris keeps no log of a game's last run, so the fix pack's rules are not
matched; a Lutris diagnosis covers the settings only. Every rule below follows
Lutris 0.5.22's own code (cited at each check); a check whose answer depends on
what a Flatpak Lutris sees inside its sandbox says it could not check.

Every test of whether a build, program or folder is there goes through
``path_state`` (True there, False gone, None cannot tell). The default tests
the path as given; Diagnose passes one that knows ProtonShift's own Flatpak.
None always becomes "could not check", never "gone".
"""

from __future__ import annotations

import os
import re
import shlex
import stat
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from .launch_check import finding
from .lutris import LutrisGame
from .lutris_config import LutrisConfig

COVERED_RUNNERS = frozenset({"wine", "linux"})

# Lutris's fixed system Wine builds (util/wine/wine.py WINE_PATHS); "system" is
# `wine` on the PATH and "System wine-<x>" is /usr/lib/wine-<x>/bin/wine.
SYSTEM_WINE_PATHS = {
    "winehq-devel": "/opt/wine-devel/bin/wine",
    "winehq-staging": "/opt/wine-staging/bin/wine",
    "wine-development": "/usr/lib/wine-development/wine",
}

# Where "System wine-<x>" builds live (util/wine/wine.py).
SYSTEM_WINE_LIB = Path("/usr/lib")

# Folders a Flatpak sandbox replaces with its own: the host can't tell what Lutris sees there.
SANDBOX_DIRS = tuple(Path(p) for p in (
    "/usr", "/app", "/etc", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/opt", "/run", "/tmp",
    "/proc", "/sys", "/dev",
))

_ENV_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")

_CONFIGURE = "In Lutris, right-click the game and choose Configure"
_UNSEEN = "can't be seen from where ProtonShift runs, so ProtonShift can't tell whether it is there."

PathState = Callable[[Path], "bool | None"]


def exists_state(path: Path) -> bool | None:
    """The default ``path_state``: whether ``path`` exists as given; None when that cannot be read."""
    try:
        return path.exists()
    except (OSError, ValueError):
        return None


def covered(runner: str) -> bool:
    """Whether Diagnose checks games that Lutris runs with this runner."""
    return runner in COVERED_RUNNERS


def _in_sandbox_dirs(path: Path) -> bool:
    return any(path == d or d in path.parents for d in SANDBOX_DIRS)


def _seen(path: Path, flatpak: bool, path_state: PathState = exists_state) -> bool | None:
    """Whether Lutris would find ``path``; None when the host can't tell."""
    if not path.is_absolute() or (flatpak and _in_sandbox_dirs(path)):
        return None
    return path_state(path)


def _sandbox_hides(path: Path | None, flatpak: bool) -> bool:
    """Whether a could-not-check for ``path`` is because of a Flatpak Lutris's sandbox."""
    return path is not None and flatpak and _in_sandbox_dirs(path)


def _exists_any_case(path: Path, path_state: PathState = exists_state) -> bool | None:
    """``path`` exists, matching each part without case as Lutris's ``fix_path_case`` does for Wine games."""
    state = path_state(path)
    if state is not False:
        return state
    current = Path(path.anchor)
    for part in path.parts[1:]:
        nxt = current / part
        if not nxt.exists() and current.is_dir():
            try:
                names = os.listdir(current)
            except OSError:
                names = []
            match = next((n for n in names if n.lower() == part.lower()), None)
            if match is not None:
                nxt = current / match
        current = nxt
    return path_state(current) is True


def _umu_state(game: LutrisGame, tool_exists: Callable[[str], bool],
               path_state: PathState = exists_state) -> bool | None:
    """Whether umu, which Lutris runs every Proton build through, is there (proton.get_umu_path)."""
    if game.install is None:
        return None
    states = [path_state(p) for p in game.install.umu_candidates()]
    if True in states:
        return True
    if game.is_flatpak:
        return None  # it may be inside the sandbox (/app/share/umu or the sandbox's PATH)
    if tool_exists("umu-run"):
        return True
    return None if None in states else False


def _folder_rows(directory: Path | None, state: bool | None, exe_target: Path | None,
                 exe_relative: bool, exe_known: bool, flatpak: bool = True) -> list[dict[str, Any]]:
    if directory is None:
        return []
    if state is None:
        return [finding(
            "info", "Could not check the game folder",
            (f"{directory} is in a place a Flatpak Lutris sees through its sandbox, which ProtonShift can't look into."
             if _sandbox_hides(directory, flatpak) else f"{directory} {_UNSEEN}"),
            id="lutris-folder-unchecked",
        )]
    if state:
        return [finding("ok", "Game folder is present", str(directory), id="lutris-folder-ok")]
    inside = exe_relative or (exe_target is not None and (exe_target == directory or directory in exe_target.parents))
    fix = (f"If you moved the game, choose its program again: {_CONFIGURE}, Game options, Executable. "
           "Otherwise reinstall the game.")
    if exe_known and not inside:
        return [finding(
            "info", "The game folder Lutris recorded is gone",
            f"Lutris has the game in {directory}, which isn't on disk. The program it starts is elsewhere, "
            "so this alone doesn't stop the game.",
            id="lutris-folder-missing",
        )]
    if inside:
        return [finding(
            "error", "The game folder is gone",
            f"Lutris has the game in {directory}, which isn't on disk any more, so the program it starts "
            "is missing too and the game can't start.",
            fix, id="lutris-folder-missing",
        )]
    return [finding(
        "warn", "The game folder is gone",
        f"Lutris has the game in {directory}, which isn't on disk any more. If the game's files were in it, "
        "the game can't start.",
        fix, id="lutris-folder-missing",
    )]


def _exe_rows(game: LutrisGame, config: LutrisConfig, directory: Path | None,
              tool_exists: Callable[[str], bool],
              path_state: PathState = exists_state) -> tuple[list[dict[str, Any]], Path | None, bool]:
    """Findings about ``game: exe``, plus where it resolves and whether it is relative to the folder.

    Wine: runners/wine.py ``game_exe`` (relative to the game folder, case fixed);
    native: runners/linux.py ``game_exe`` and ``play`` (relative to the folder,
    or found on the PATH when there is none; must be executable).
    """
    raw = config.exe
    choose = f"{_CONFIGURE}, Game options, Executable."
    if not raw.strip():
        return [finding(
            "error", "No program is set to start the game",
            "The game's Lutris settings have no executable, so Lutris has nothing to start.",
            f"Choose the game's program: {choose}",
            id="lutris-exe-unset",
        )], None, False
    flatpak = game.is_flatpak
    exe = Path(os.path.expanduser(raw))
    target: Path | None
    relative = False
    if exe.is_absolute():
        target = exe
    elif directory is not None:
        target, relative = directory / exe, True
    else:
        target = None
    unchecked = finding(
        "info", "Could not check the game's program",
        (f"{raw} is relative and Lutris has no folder for the game, so it depends on where Lutris runs."
         if target is None else
         f"{target} is in a place a Flatpak Lutris sees through its sandbox, which ProtonShift can't look into."),
        id="lutris-exe-unchecked",
    )
    if target is None:
        if game.runner == "linux" and "/" not in raw and not flatpak:
            # linux.game_exe: no folder and no path, so Lutris looks it up on the PATH.
            if tool_exists(raw):
                return [finding("ok", "The game's program is installed", raw, id="lutris-exe-ok")], None, False
            return [finding(
                "error", "The game's program isn't installed",
                f"Lutris starts `{raw}`, which wasn't found on this system, so it stops with a missing executable error.",
                f"Install it, or choose another program: {choose}",
                id="lutris-exe-missing",
            )], None, False
        return [unchecked], None, False
    if flatpak and _in_sandbox_dirs(target):
        return [unchecked], target, relative
    exists = _exists_any_case(target, path_state) if game.runner == "wine" else path_state(target)
    if exists is None:
        return [finding("info", "Could not check the game's program", f"{target} {_UNSEEN}",
                        id="lutris-exe-unchecked")], target, relative
    if not exists:
        return [finding(
            "error", "The game's program is missing",
            f"Lutris starts {target}, which isn't on disk, so it stops with a missing executable error.",
            f"If the game moved, choose its program again: {choose} Otherwise reinstall the game.",
            id="lutris-exe-missing",
        )], target, relative
    if game.runner == "linux":
        try:
            runnable = bool(target.stat().st_mode & stat.S_IXUSR)
        except OSError:
            runnable = True  # can't tell; say nothing rather than a false error
        if not runnable:
            return [finding(
                "error", "The game's program isn't allowed to run",
                f"{target} exists but isn't marked as executable, and Lutris refuses to start it.",
                f"Make it executable, for example: chmod u+x {shlex.quote(str(target))}",
                id="lutris-exe-not-executable",
            )], target, relative
    return [finding("ok", "The game's program is present", str(target), id="lutris-exe-ok")], target, relative


def _wine_rows(game: LutrisGame, config: LutrisConfig, tool_exists: Callable[[str], bool],
               proton_dirs: Sequence[Path] | None, path_state: PathState = exists_state) -> list[dict[str, Any]]:
    """The Wine build, umu, and the 32-bit rule.

    runners/wine.py ``read_version_from_config`` and ``get_executable``: a build
    that is gone falls back to the default, GE-Proton through umu; Custom with
    no path raises. util/wine/proton.py: Proton builds are found in Lutris's
    Wine folder and Steam's folders, only when umu is there, and must hold
    dist/bin/wine or files/bin/wine. ``get_command``: Proton refuses a 32-bit prefix.
    """
    flatpak = game.is_flatpak
    install = game.install
    version = config.wine_version
    umu = _umu_state(game, tool_exists, path_state)
    runtime_updates = install.runtime_updates if install else True
    out: list[dict[str, Any]] = []
    pick = f"{_CONFIGURE}, Runner options, Wine version"
    state: bool | None  # the chosen build is there
    uses_proton: bool | None = None  # what the game ends up running with; None when unknown
    proton_dir: Path | None = None
    label = version
    why_unchecked = "a Flatpak Lutris looks for it inside its sandbox, which ProtonShift can't look into."

    if not version:
        label, state, uses_proton = "Lutris's default (GE-Proton)", True, True
    elif version == "custom":
        path = config.custom_wine_path
        if not path:
            return [finding(
                "error", "Wine version is set to Custom with no program chosen",
                "Custom needs the path to a wine program. Without one Lutris stops with an error before the game starts.",
                f"{pick}: pick an installed build, or set Custom Wine executable (shown with Advanced on).",
                id="lutris-wine-custom-empty",
            )]
        label = path
        state = _seen(Path(path), flatpak, path_state)
        if state:
            uses_proton = False
        elif not Path(path).is_absolute():
            why_unchecked = "the path is relative, so it depends on where Lutris runs."
        elif state is None and not _sandbox_hides(Path(path), flatpak):
            why_unchecked = f"it {_UNSEEN}"
    elif version == "system":
        state = None if flatpak else bool(tool_exists("wine"))
        uses_proton = False if state else None
    elif version in SYSTEM_WINE_PATHS or (version.startswith("System ") and "/" not in version):
        path = (Path(SYSTEM_WINE_PATHS[version]) if version in SYSTEM_WINE_PATHS
                else SYSTEM_WINE_LIB / version[len("System "):] / "bin" / "wine")
        state = _seen(path, flatpak, path_state)
        uses_proton = False if state else None
        if state is None and not _sandbox_hides(path, flatpak):
            why_unchecked = f"it {_UNSEEN}"
    elif install is None or "/" in version or version in (".", ".."):
        state = None
        why_unchecked = "ProtonShift doesn't know where this Lutris keeps its Wine builds."
    else:
        own = install.wine_dir / version
        own_proton, own_wine = path_state(own / "proton"), path_state(own / "bin" / "wine")
        if own_proton:
            proton_dir, state = own, True
        elif own_wine:
            state, uses_proton = True, False
        elif own_proton is None or own_wine is None:
            state = None
            why_unchecked = f"Lutris's Wine folder {_UNSEEN}"
        elif proton_dirs is None:
            state = None
            why_unchecked = "Steam's library list couldn't be read, and the build may be in a Steam library."
        else:
            looked = [(d / sub / version, path_state(d / sub / version / "proton"))
                      for d in proton_dirs for sub in ("common", "")]
            found = next((where for where, there in looked if there), None)
            if found is None and any(there is None for _, there in looked):
                state = None
                why_unchecked = f"a Steam folder Lutris looks in {_UNSEEN}"
            elif found is None:
                state = False
            elif flatpak:
                state = None
                why_unchecked = "it is in a Steam folder, and a Flatpak Lutris may not be allowed to see it."
            else:
                proton_dir, state = found, True
        if proton_dir is not None:
            uses_proton = True

    if state is None:
        out.append(finding(
            "info", f"Could not check the Wine build: {label}",
            f"The game is set to use {label}, but {why_unchecked}",
            id="lutris-wine-unchecked",
        ))
    elif state is False:
        uses_proton = True  # Lutris falls back to its default build
        out.append(finding(
            "error" if umu is False and not runtime_updates else "warn",
            f"The Wine build for this game is gone: {label}",
            "Lutris falls back to its default build, GE-Proton, so the game may not run the way it did "
            "when it was set up.",
            f"{pick}: pick a build that is installed, or install this one again from the Wine runner's "
            "Manage Versions.",
            id="lutris-wine-gone",
        ))
    elif proton_dir is not None and umu:
        inside = [path_state(proton_dir / sub / "bin" / "wine") for sub in ("dist", "files")]
        wine = True if True in inside else (None if None in inside else False)
        if wine is None:
            out.append(finding(
                "info", f"Could not check the Wine build: {label}", f"Its folder {proton_dir} {_UNSEEN}",
                id="lutris-wine-unchecked",
            ))
        elif not wine:
            out.append(finding(
                "error", f"The Proton build is incomplete: {label}",
                f"{proton_dir} has no wine program in dist/bin or files/bin, and Lutris stops with an error "
                "instead of falling back.",
                f"Install the build again, or pick another: {pick}.",
                id="lutris-wine-broken",
            ))
        else:
            out.append(finding("ok", f"Wine build is installed: {label}", str(proton_dir), id="lutris-wine-ok"))
    elif version and proton_dir is None:
        out.append(finding("ok", f"Wine build is installed: {label}", id="lutris-wine-ok"))

    if uses_proton:
        if umu is False:
            out.append(finding(
                "warn" if runtime_updates else "error",
                "umu isn't installed, and Lutris runs Proton through it",
                "Lutris starts every Proton build, its default one included, with umu, and found none. "
                + ("Lutris downloads it with its runtime when it starts; if that fails, the game won't start."
                   if runtime_updates else
                   "Runtime updates are switched off in Lutris, so it won't download it, and the game won't start."),
                ("Start Lutris once while online so it can download its runtime, "
                 if runtime_updates else "Switch runtime updates back on in Lutris's preferences, ")
                + "or install umu-launcher from your package manager.",
                id="lutris-umu-missing",
            ))
        elif umu is None:
            out.append(finding(
                "info", "Could not check for umu",
                "Lutris runs Proton through umu. A Flatpak Lutris may have it inside its sandbox, "
                "which ProtonShift can't look into.",
                id="lutris-umu-unchecked",
            ))
        elif not version:
            out.append(finding("ok", f"Uses {label}", "umu, which runs it, is installed.", id="lutris-wine-ok"))
        if config.arch == "win32":
            out.append(finding(
                "error", "Proton can't run this game's 32-bit prefix",
                "The prefix architecture is set to 32-bit, and Lutris refuses to start a Proton build with it.",
                f"{pick}: choose a build that is not Proton. Or set Prefix architecture back to Auto under "
                "Game options (Lutris shows it only while a non-Proton build is chosen).",
                id="lutris-proton-32bit",
            ))
    return out


def _prefix_rows(game: LutrisGame, config: LutrisConfig,
                 path_state: PathState = exists_state) -> list[dict[str, Any]]:
    """runners/wine.py ``prefix_path`` and ``prelaunch``: Lutris creates a missing prefix, but a broken link stops it."""
    where = f"{_CONFIGURE}, Game options, Wine prefix."
    if not config.prefix:
        return [finding(
            "info", "No Wine prefix is set for this game",
            "Lutris looks for one around the game's program. Without one, Wine uses a default folder that "
            "other games can share and change.",
            f"To keep this game apart, set a prefix: {where}",
            id="lutris-prefix-unset",
        )]
    prefix = Path(os.path.expanduser(config.prefix))
    there = _seen(prefix, game.is_flatpak, path_state)
    registry = path_state(prefix / "user.reg") if there is not None else None
    if there is None or registry is None:
        hidden = not prefix.is_absolute() or _sandbox_hides(prefix, game.is_flatpak)
        return [finding(
            "info", "Could not check the Wine prefix",
            f"{config.prefix} is relative or in a place a Flatpak Lutris sees through its sandbox."
            if hidden else f"{config.prefix} {_UNSEEN}",
            id="lutris-prefix-unchecked",
        )]
    if not there and prefix.is_symlink():
        return [finding(
            "error", "The Wine prefix is a broken link",
            f"{prefix} points to a folder that isn't there, and Lutris stops before starting the game.",
            f"Point the link at the right folder, or choose another prefix: {where}",
            id="lutris-prefix-broken-link",
        )]
    if registry:
        return [finding("ok", "Wine prefix exists", str(prefix), id="lutris-prefix-ok")]
    return [finding(
        "info", "No Wine prefix yet",
        f"Lutris creates it in {prefix} the first time the game starts. A first launch takes longer.",
        id="lutris-prefix-none",
    )]


def _prefix_command_rows(game: LutrisGame, config: LutrisConfig, tool_exists: Callable[[str], bool],
                         path_state: PathState = exists_state) -> list[dict[str, Any]]:
    """runner_interpreter.get_launch_parameters: ``shlex.split(os.path.expandvars(...))`` in front
    of the command, which the lutris-wrapper script starts with Popen, no shell."""
    cmd = config.prefix_command
    if not cmd.strip():
        return []
    where = f"{_CONFIGURE}, System options, Command prefix (shown with Advanced on)."
    try:
        words = shlex.split(os.path.expandvars(cmd))
    except ValueError:
        return [finding(
            "error", "Lutris can't read the command prefix",
            f"`{cmd}` has a quote that isn't closed, so Lutris stops with an error before starting the game.",
            f"Fix or clear it: {where}",
            id="lutris-prefix-command-unreadable",
        )]
    if not words:
        return []
    first = words[0]
    try:
        raw_first = shlex.split(cmd)[0]
    except (ValueError, IndexError):
        raw_first = cmd
    if _ENV_RE.match(raw_first):
        return [finding(
            "error", "The command prefix starts with a variable setting",
            f"Lutris runs `{cmd}` without a shell, so `{raw_first}` is taken as the name of a program, "
            "which doesn't exist, and the game fails to start.",
            f"Set variables under System options, Environment variables, and keep only programs in the "
            f"command prefix: {where}",
            id="lutris-prefix-command-env",
        )]
    if "$" in raw_first:
        return [finding(
            "info", "Could not check the command prefix",
            f"`{cmd}` starts with an environment variable, which Lutris fills in from its own environment.",
            id="lutris-prefix-command-unchecked",
        )]
    if "/" in first:
        state = _seen(Path(first), game.is_flatpak, path_state)
    else:
        state = None if game.is_flatpak else bool(tool_exists(first))
    if state is None:
        return [finding(
            "info", "Could not check the command prefix",
            f"`{first}` is relative or something a Flatpak Lutris looks for inside its sandbox, "
            "which ProtonShift can't look into.",
            id="lutris-prefix-command-unchecked",
        )]
    if state:
        return [finding("ok", f"Command prefix is installed: {first}", cmd, id="lutris-prefix-command-ok")]
    return [finding(
        "error", f"The command prefix program isn't installed: {first}",
        f"Lutris puts `{cmd}` in front of the game. `{first}` wasn't found, so the game fails to start, "
        "with only a line in Lutris's log to say why.",
        f"Install {first}, or remove it: {where}",
        id="lutris-prefix-command-missing",
    )]


def check_lutris(
    *,
    game: LutrisGame,
    config: LutrisConfig | None,
    tool_exists: Callable[[str], bool],
    proton_dirs: Sequence[Path] | None = None,
    path_state: PathState = exists_state,
) -> list[dict[str, Any]]:
    """All findings for one Lutris game, most serious first.

    ``config`` is ``lutris_config.merged_config(game)``; None means the
    settings couldn't be read with certainty. ``proton_dirs`` is
    ``lutris.proton_search_dirs()``; None means a Proton build that isn't in
    Lutris's own Wine folder can't be called gone. ``tool_exists`` tells
    whether a command is on the host's PATH; ``path_state`` whether a path
    is there (see the module docstring).
    """
    if not covered(game.runner):
        what = f"the {game.runner} runner" if game.runner else "a runner Lutris didn't record"
        return [finding(
            "info", "Diagnose doesn't check this kind of Lutris game",
            f"It checks games Lutris runs with Wine or as native Linux games. This one uses {what}, "
            "so look in Lutris itself for what is wrong.",
            id="lutris-not-covered",
        )]

    out: list[dict[str, Any]] = []
    directory = Path(game.directory).expanduser() if game.directory else None
    folder_state = _seen(directory, game.is_flatpak, path_state) if directory is not None else None

    if config is None:
        out.append(finding(
            "info", "Could not check this game's Lutris settings",
            "Its settings file couldn't be found or uses YAML that ProtonShift can't read with certainty, "
            "so the program, Wine build, prefix and command prefix were not checked.",
            id="lutris-settings-unchecked",
        ))
        out += _folder_rows(directory, folder_state, None, False, False, game.is_flatpak)
    elif not config.game_file_found:
        out.append(finding(
            "error", "Lutris has no settings file for this game",
            f"Lutris looks for {game.config_path}, which isn't there, so the game has no program to start.",
            "Reinstall the game in Lutris, or add it again with its program.",
            id="lutris-settings-missing",
        ))
        out += _folder_rows(directory, folder_state, None, False, False, game.is_flatpak)
    else:
        exe_rows, target, relative = _exe_rows(game, config, directory, tool_exists, path_state)
        exe_known = target is not None and exe_rows[0]["level"] in ("ok", "error")
        folder_rows = _folder_rows(directory, folder_state, target, relative, exe_known, game.is_flatpak)
        out += folder_rows
        folder_gone = any(f["id"] == "lutris-folder-missing" and f["level"] == "error" for f in folder_rows)
        if not (folder_gone and exe_rows[0]["id"] == "lutris-exe-missing"):
            out += exe_rows  # a program inside a missing folder is the folder's finding
        if game.runner == "wine":
            out += _wine_rows(game, config, tool_exists, proton_dirs, path_state)
            out += _prefix_rows(game, config, path_state)
        out += _prefix_command_rows(game, config, tool_exists, path_state)

    out.append(finding(
        "info", "Lutris keeps no log of the last run",
        "So Diagnose checked this game's settings only. To see why a run failed, start the game from Lutris "
        "and open its log: right-click the game, Show logs.",
        id="lutris-no-log",
    ))
    order = {"error": 0, "warn": 1, "info": 2, "ok": 3}
    out.sort(key=lambda f: order.get(f["level"], 4))  # stable: keeps the order within a level
    return out
