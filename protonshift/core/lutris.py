"""Lutris game discovery from pga.db and the games' YAML files.

Read only: ProtonShift never writes a Lutris file. Paths follow Lutris 0.5.22
(``settings.py``): the data folder holds ``pga.db`` and ``runners/``; the config
folder holds ``lutris.conf``, ``system.yml``, ``runners/*.yml`` and ``games/``.
The config folder is ``<XDG config>/lutris`` when that exists, otherwise the
data folder. A Flatpak Lutris has the same layout under
``~/.var/app/net.lutris.Lutris/{data,config}``.
"""

from __future__ import annotations

import configparser
import os
import re
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

import vdf

from .host import in_flatpak
from .lutris_config import read_yaml_file

FLATPAK_APP_ID = "net.lutris.Lutris"


def _xdg(var: str, default: Path) -> Path:
    # GLib's rule: the variable counts only when it holds an absolute path.
    # Inside our own sandbox the variable is ProtonShift's, not the user's Lutris's.
    value = "" if in_flatpak() else os.environ.get(var, "")
    return Path(value) if os.path.isabs(value) else default


_NATIVE_DATA = _xdg("XDG_DATA_HOME", Path.home() / ".local" / "share") / "lutris"
_NATIVE_CONFIG = _xdg("XDG_CONFIG_HOME", Path.home() / ".config") / "lutris"
_FLATPAK_BASE = Path.home() / ".var" / "app" / FLATPAK_APP_ID
_FLATPAK_DATA = _FLATPAK_BASE / "data" / "lutris"
_FLATPAK_CONFIG = _FLATPAK_BASE / "config" / "lutris"

# Lutris data folders, in the order they are tried (native first).
LUTRIS_ROOTS = [_NATIVE_DATA, _FLATPAK_DATA]
# The config folder Lutris prefers for each data folder; a data folder not
# listed here (or whose config folder does not exist) is its own config folder.
LUTRIS_CONFIG_DIRS: dict[Path, Path] = {_NATIVE_DATA: _NATIVE_CONFIG, _FLATPAK_DATA: _FLATPAK_CONFIG}
# Data folders that belong to the Flatpak build.
FLATPAK_ROOTS: set[Path] = {_FLATPAK_DATA}

# umu's entry points, newest first, and the system folders a native Lutris
# looks in for <dir>/umu (util/wine/proton.py get_umu_path).
UMU_ENTRY_POINTS = ("umu-run", "umu_run.py")
UMU_SYSTEM_DIRS = (Path("/usr/local/share"), Path("/usr/share"), Path("/opt"))

# Where Lutris looks for Steam (util/steam/config.py STEAM_DATA_DIRS).
STEAM_DATA_DIRS = (
    "~/.steam/debian-installation",
    "~/.steam",
    "~/.local/share/steam",
    "~/.local/share/Steam",
    "~/snap/steam/common/.local/share/Steam",
    "~/.steam/steam",
    "~/.var/app/com.valvesoftware.Steam/data/steam",
    "~/.var/app/com.valvesoftware.Steam/data/Steam",
    "/usr/share/steam",
    "/usr/local/share/steam",
)


@dataclass(frozen=True)
class LutrisInstall:
    """One Lutris installation: where its files are and the settings that move them."""

    data_dir: Path
    config_dir: Path
    flatpak: bool = False
    settings: Mapping[str, str] = field(default_factory=dict)  # the [lutris] section of lutris.conf

    @property
    def games_dir(self) -> Path:
        return self.config_dir / "games"

    @property
    def runner_dir(self) -> Path:
        return Path(self.settings.get("runner_dir") or self.data_dir / "runners")

    @property
    def wine_dir(self) -> Path:
        """Where Lutris keeps its own Wine (and Proton) builds."""
        return self.runner_dir / "wine"

    @property
    def runtime_dir(self) -> Path:
        return Path(self.settings.get("runtime_dir") or self.data_dir / "runtime")

    @property
    def runtime_updates(self) -> bool:
        """Lutris downloads its runtime (umu among it) when it starts, unless this is switched off."""
        return self.settings.get("auto_update_runtime", "").casefold() != "false"

    def umu_candidates(self) -> list[Path]:
        """Files Lutris tries for umu, as seen from the host (``get_umu_path``).

        ``umu-run`` on the PATH is the caller's to test. A Flatpak Lutris also
        looks inside its sandbox (``/app/share``, its own ``/usr``), which the
        host can't see, so only the runtime folder and a custom path count.
        """
        bases: list[Path] = []
        custom = self.settings.get("umu_path", "")
        if custom:
            bases.append(Path(custom))
        if not self.flatpak:
            bases += [d / "umu" for d in UMU_SYSTEM_DIRS]
        bases.append(self.runtime_dir / "umu")
        return [base / entry for base in bases for entry in UMU_ENTRY_POINTS]

    @property
    def db_path(self) -> Path:
        return Path(self.settings.get("pga_path") or self.data_dir / "pga.db")


@dataclass
class LutrisGame:
    app_id: str  # slug
    name: str
    install_path: Path | None  # the game folder, only when it exists
    prefix_path: Path | None  # the Wine prefix, only when it exists
    runner: str = ""   # "wine", "linux", "steam", an emulator name, ...
    service: str = ""  # store the game came from ("gog", "egs", ...), if any
    directory: str = ""  # the game folder as Lutris recorded it, even when it is gone
    config_path: Path | None = None  # the game's YAML; None when it can't be located
    install: LutrisInstall | None = None

    @property
    def is_native(self) -> bool:
        """A Linux-native game: no Wine prefix to manage."""
        return self.runner == "linux"

    @property
    def is_flatpak(self) -> bool:
        """The game belongs to a Flatpak Lutris (its sandbox sees a different /usr and PATH)."""
        return bool(self.install and self.install.flatpak)

    @property
    def compatdata_path(self) -> Path | None:
        """Wine prefix, analogous to Steam compatdata."""
        return self.prefix_path


def _read_settings(config_dir: Path) -> dict[str, str]:
    """The [lutris] section of lutris.conf, as Lutris's SettingsIO reads it."""
    parser = configparser.ConfigParser()
    try:
        parser.read(config_dir / "lutris.conf", encoding="utf-8")
    except (configparser.Error, OSError, UnicodeDecodeError):
        return {}
    if not parser.has_section("lutris"):
        return {}
    out: dict[str, str] = {}
    for key in ("runner_dir", "runtime_dir", "umu_path", "auto_update_runtime", "pga_path"):
        try:
            value = parser.get("lutris", key, fallback="")
        except configparser.Error:
            continue
        if value:
            out[key] = value
    return out


def find_install() -> LutrisInstall | None:
    """The first Lutris installation with a game database."""
    for root in LUTRIS_ROOTS:
        preferred = LUTRIS_CONFIG_DIRS.get(root)
        config_dir = preferred if preferred is not None and preferred.exists() else root
        install = LutrisInstall(
            data_dir=root,
            config_dir=config_dir,
            flatpak=root in FLATPAK_ROOTS,
            settings=_read_settings(config_dir),
        )
        if install.db_path.exists():
            return install
    return None


def _game_config_path(install: LutrisInstall, slug: str, configpath: str) -> Path | None:
    """The game's YAML: ``games/<configpath>.yml`` (config.py game_config_path).

    Without a ``configpath`` (very old databases), a file named for the slug,
    but only when exactly one matches: Lutris names them ``<slug>-<time>.yml``;
    the older ``<anything>-<slug>.yml`` pattern ProtonShift used is kept too.
    """
    if configpath:
        if "/" in configpath or configpath in (".", ".."):
            return None
        return install.games_dir / f"{configpath}.yml"
    if not slug or not install.games_dir.is_dir():
        return None
    lutris_name = re.compile(re.escape(slug) + r"-[0-9]+")
    try:
        matches = {p for p in install.games_dir.glob("*.yml")
                   if lutris_name.fullmatch(p.stem) or p.stem.endswith(f"-{slug}")}
    except OSError:
        return None
    return matches.pop() if len(matches) == 1 else None


_PREFIX_LINE = re.compile(r"^\s*prefix:\s*['\"]?(.+?)['\"]?\s*$", re.MULTILINE)


def _prefix_from_file(path: Path | None) -> Path | None:
    """The game's Wine prefix, when it exists.

    Read from ``game: prefix``; for a file outside what the YAML reader can
    read with certainty, the first ``prefix:`` line, as ProtonShift did before,
    so the prefix tools keep working (Diagnose does not use this).
    """
    if path is None:
        return None
    doc = read_yaml_file(path)
    value = ""
    if doc is not None:
        game = doc.get("game")
        if isinstance(game, dict) and isinstance(game.get("prefix"), str):
            value = game["prefix"]
    else:
        try:
            m = _PREFIX_LINE.search(path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            m = None
        value = m.group(1).strip() if m else ""
    if not value:
        return None
    prefix = Path(value).expanduser()
    return prefix if prefix.exists() else None


def discover_lutris_games() -> list[LutrisGame]:
    """Discover installed Lutris games from pga.db."""
    install = find_install()
    if install is None:
        return []

    games: list[LutrisGame] = []
    try:
        # Read-only: the Flathub build only gets a read-only view of Lutris's
        # data, and we never write to it anyway.
        conn = sqlite3.connect(install.db_path.as_uri() + "?mode=ro", uri=True, timeout=2)
    except sqlite3.Error:
        return []
    try:
        conn.row_factory = sqlite3.Row
        cur = conn.execute(
            "SELECT * FROM games "
            "WHERE installed = 1 AND slug IS NOT NULL AND slug != '' ORDER BY name"
        )
        for row in cur:
            name = row["name"] or row["slug"]
            slug = row["slug"]
            # runner/service/configpath columns are absent from very old Lutris databases
            columns = row.keys()
            raw_dir = str(row["directory"] or "")
            directory = Path(raw_dir).expanduser() if raw_dir else None
            configpath = str(row["configpath"] or "") if "configpath" in columns else ""
            config_path = _game_config_path(install, slug, configpath)
            games.append(
                LutrisGame(
                    app_id=slug,
                    name=str(name),
                    install_path=directory if directory is not None and directory.exists() else None,
                    prefix_path=_prefix_from_file(config_path),
                    runner=str(row["runner"] or "") if "runner" in columns else "",
                    service=str(row["service"] or "") if "service" in columns else "",
                    directory=raw_dir,
                    config_path=config_path,
                    install=install,
                )
            )
    except (sqlite3.Error, KeyError):
        pass
    finally:
        conn.close()

    return games


# --- Proton builds Lutris can see in Steam's folders ------------------------------


def _get_ci(mapping: object, *path: str) -> object:
    """A nested value from a vdf mapping, keys compared without case (as Lutris does)."""
    for key in path:
        if not isinstance(mapping, dict):
            return None
        mapping = next((v for k, v in mapping.items() if str(k).lower() == key.lower()), None)
    return mapping


def _load_vdf(path: Path) -> dict | None:
    """The parsed file; ``{}`` when it is not there, None when it can't be read."""
    if not path.exists():
        return {}
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            data = vdf.load(f)
    except (SyntaxError, ValueError, OSError):
        return None
    return data if isinstance(data, dict) else None


def proton_search_dirs() -> list[Path] | None:
    """Steam folders Lutris searches for Proton builds (``get_steamapps_dirs``).

    Lutris looks for ``<dir>/<name>/proton`` and ``<dir>/common/<name>/proton``
    in each, after its own Wine folder. None when Steam's library list exists
    but can't be read, so a build that is not found can't be called gone.
    """
    dirs: list[Path] = []
    extra = os.environ.get("STEAM_EXTRA_COMPAT_TOOLS_PATHS", "")
    dirs += [Path(p) for p in extra.split(":") if p]
    steam_dir: Path | None = None
    for data_dir in STEAM_DATA_DIRS:
        base = Path(data_dir).expanduser()
        if steam_dir is None and (base / "steamapps").exists():
            steam_dir = base
        for sub in ("steamapps", "compatibilitytools.d"):
            if (base / sub).is_dir():
                dirs.append(base / sub)
    if steam_dir is not None:
        config = _load_vdf(steam_dir / "config" / "config.vdf")
        library = _load_vdf(steam_dir / "config" / "libraryfolders.vdf")
        if config is None or library is None:
            return None
        steam = _get_ci(config, "InstallConfigStore", "Software", "Valve", "Steam")
        i = 1
        while isinstance(steam, dict) and _get_ci(steam, f"BaseInstallFolder_{i}") is not None:
            dirs.append(Path(str(_get_ci(steam, f"BaseInstallFolder_{i}"))) / "steamapps")
            i += 1
        folders = _get_ci(library, "libraryfolders")
        if isinstance(folders, dict):
            for entry in folders.values():
                if not isinstance(entry, dict) or not entry.get("path"):
                    continue
                if "mounted" in entry and entry.get("mounted") != "1":
                    continue
                dirs.append(Path(str(entry["path"])) / "steamapps")
    unique: list[Path] = []
    for d in dirs:
        if d not in unique and d.is_dir():
            unique.append(d)
    return unique
