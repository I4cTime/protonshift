"""Heroic's log of a game's last launch, and whether Heroic is running.

Heroic writes ``<state>/Heroic/logs/games/<appName>_<runner>/launch.log``
(``getLogFilePath`` in upstream ``src/backend/logger/paths.ts``), where
``<state>`` is ``$XDG_STATE_HOME`` or ``~/.local/state``. The file holds the
last run only; the one before is renamed ``launch.log.old``. The game's own
output, so the Wine, Proton and DXVK lines, is in it only when the game's
verbose logs setting is on.

Read the tail with ``proton_log.read_tail``.
"""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Callable
from pathlib import Path

from .heroic import HeroicGame, is_flatpak_root, resolve_heroic_root
from .host import host_run, in_flatpak

Runner = Callable[..., subprocess.CompletedProcess]

_TIMEOUT = 5

# ProtonShift's store name -> the runner name Heroic puts in the log folder.
RUNNERS = {"epic": "legendary", "gog": "gog", "amazon": "nile", "sideload": "sideload"}

# The app id becomes a folder name: no separators, no "." or "..".
_APP_ID_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$")


def _state_home(root: Path) -> Path:
    """Where the Heroic that owns ``root`` keeps its state folder."""
    if is_flatpak_root(root):
        # root is ~/.var/app/<id>/config/heroic. The Flatpak sets
        # XDG_STATE_HOME to ~/.var/app/<id>/.local/state, and its manifest
        # persists the whole sandbox home there (--persist=.), so both ways
        # Heroic's ~/.local/state lands in the app's own folder.
        return root.parent.parent / ".local" / "state"
    custom = "" if in_flatpak() else os.environ.get("XDG_STATE_HOME", "").strip()
    # Inside our own sandbox XDG_STATE_HOME is ProtonShift's, not Heroic's.
    if custom and Path(custom).is_absolute():
        return Path(custom)
    return Path.home() / ".local" / "state"


def log_path(game: HeroicGame, root: Path | None = None) -> Path | None:
    """Where Heroic writes this game's launch log, whether or not it exists yet.

    None when Heroic is not found, the store is unknown, or the id could not
    be a folder name. ``root`` is the Heroic config root; it defaults to the
    one ``heroic.resolve_heroic_root`` finds.
    """
    runner = RUNNERS.get(game.store)
    if runner is None or not _APP_ID_RE.match(game.app_id or ""):
        return None
    root = root or resolve_heroic_root()
    if root is None:
        return None
    return _state_home(root) / "Heroic" / "logs" / "games" / f"{game.app_id}_{runner}" / "launch.log"


def heroic_running(run: Runner = host_run) -> bool | None:
    """Whether Heroic is running; None when that could not be found out.

    Heroic is an Electron app whose program is named ``heroic`` in the native
    packages (``/opt/Heroic/heroic``), the AppImage and the Flatpak
    (``/app/bin/heroic/heroic``), and the Flatpak's processes are visible
    from the host, so one exact name match covers all of them.
    """
    try:
        proc = run(["pgrep", "-x", "heroic"], capture_output=True, text=True, timeout=_TIMEOUT)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if proc.returncode == 0:
        return True
    if proc.returncode == 1:
        return False
    return None
