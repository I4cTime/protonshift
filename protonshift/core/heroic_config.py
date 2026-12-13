"""Heroic Games Launcher per-game config read/write via GamesConfig JSON.

A game's settings file is ``<heroic root>/GamesConfig/<appName>.json``, shaped
``{"<appName>": {settings}, "version": "v0", "explicit": true}``. Heroic reads
a game's settings as its own block over the global ``defaultSettings`` in
``<heroic root>/config.json``, which in turn sit over Heroic's built-in
defaults (``GameConfigV0.getSettings`` and ``GlobalConfig.getFactoryDefaults``
upstream). A key missing from the game's block therefore means "the global
default", not "off"; everything here that reports a setting reports it that
way.

Heroic keeps a game's settings in memory while it runs and rewrites the whole
file on any change, so a write made here while Heroic is open can be lost.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .fsutil import atomic_write_text
from .heroic import is_flatpak_root, resolve_heroic_root
from .paths import sanitize_filename

# The kinds of build ``wineVersion.type`` names (Heroic's WineInstallation).
WINE_TYPES = frozenset({"wine", "proton", "crossover", "toolkit"})

_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


@dataclass
class HeroicWineVersion:
    name: str = ""
    bin: str = ""
    wine_type: str = ""  # "wine" | "proton"


@dataclass
class HeroicGameConfig:
    """What the Heroic settings card shows: the values Heroic would use."""

    app_id: str
    exists: bool = False
    wine_prefix: str = ""
    wine_version: HeroicWineVersion = field(default_factory=HeroicWineVersion)
    enable_esync: bool = True
    enable_fsync: bool = True
    auto_install_dxvk: bool = True
    auto_install_vkd3d: bool = True
    show_fps: bool = False
    show_mangohud: bool = False
    use_game_mode: bool = False
    nvidia_prime: bool = False
    saves_path: str = ""
    target_exe: str = ""


@dataclass(frozen=True)
class HeroicWine:
    """One Wine or Proton build as Heroic stores it in ``wineVersion``.

    ``type`` is one of ``WINE_TYPES``. Heroic only accepts a ``wine`` build
    when its ``wineserver`` exists too, so that path is kept with it.
    """

    name: str
    bin: str
    type: str
    wineserver: str = ""
    lib: str = ""
    lib32: str = ""


@dataclass(frozen=True)
class HeroicLaunchSettings:
    """The settings that decide how Heroic launches a game, as Heroic sees them.

    ``wine`` is the build the game runs with (its own, else Heroic's default);
    ``own_wine`` is True when the game's own block names a build;
    ``default_wine`` is the global default build. Either build is None when
    no file names one (Heroic then picks one itself at run time).
    ``exists`` is False when the game has no settings file: everything is then
    Heroic's default.
    """

    env: tuple[tuple[str, str], ...]
    wrappers: tuple[tuple[str, str], ...]
    launcher_args: str
    wine: HeroicWine | None
    own_wine: bool
    default_wine: HeroicWine | None
    verbose_logs: bool
    use_game_mode: bool
    show_mangohud: bool
    target_exe: str
    wine_prefix: str
    exists: bool


class _Shape(Exception):
    """A value in a settings file is not of the type Heroic writes there."""


def _get_games_config_dir() -> Path | None:
    root = resolve_heroic_root()
    if not root:
        return None
    return root / "GamesConfig"


def _config_file_for(app_id: str, cfg_dir: Path) -> Path:
    return cfg_dir / f"{sanitize_filename(app_id, fallback='unknown')}.json"


def _factory_defaults(flatpak: bool) -> dict[str, Any]:
    """Heroic's built-in Linux defaults for the keys read here.

    From ``GlobalConfig.getFactoryDefaults`` upstream; ``showMangohud``,
    ``launcherArgs`` and ``targetExe`` are not in it, so they are off/empty.
    The default build is worked out by Heroic at run time, so it is absent.
    """
    return {
        "autoInstallDxvk": True,
        "autoInstallVkd3d": True,
        "enableEsync": True,
        "enableFsync": True,
        "enviromentOptions": [],
        "nvidiaPrime": False,
        "showFps": False,
        "showMangohud": False,
        "useGameMode": flatpak,
        "verboseLogs": True,
        "wrapperOptions": [],
    }


def _load_json_strict(path: Path) -> object:
    """Parsed JSON. Raises OSError or ValueError when it cannot be read."""
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _global_defaults(cfg_dir: Path) -> dict[str, Any] | None:
    """Heroic's defaults for every game: built-in ones under ``config.json``'s
    ``defaultSettings``. None when ``config.json`` exists and cannot be used
    (Heroic would fail on it too)."""
    root = cfg_dir.parent
    merged = _factory_defaults(is_flatpak_root(root))
    config_file = root / "config.json"
    if not config_file.exists():
        return merged
    try:
        data = _load_json_strict(config_file)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("defaultSettings"), dict):
        return None
    merged.update(data["defaultSettings"])
    return merged


def _read_game_file(app_id: str, cfg_dir: Path) -> tuple[bool, dict[str, Any] | None]:
    """``(exists, block)`` for a game's file; ``block`` None when it is unusable.

    A file without the game's key is read as an empty block, as Heroic does.
    """
    cfg_file = _config_file_for(app_id, cfg_dir)
    if not cfg_file.exists():
        return False, {}
    try:
        data = _load_json_strict(cfg_file)
    except (OSError, ValueError):
        return True, None
    if not isinstance(data, dict):
        return True, None
    block = data.get(app_id, {})
    return True, block if isinstance(block, dict) else None


def _read_config_file(app_id: str) -> dict[str, Any] | None:
    cfg_dir = _get_games_config_dir()
    if not cfg_dir or not cfg_dir.exists():
        return None
    exists, block = _read_game_file(app_id, cfg_dir)
    return block if exists else None


def _write_config_file(
    app_id: str, config: dict[str, Any], remove: Iterable[str] = ()
) -> bool:
    """Merge ``config`` into the game's block and drop the ``remove`` keys.

    Every other key, in the block and around it, is kept. Fails closed: a
    file that exists but does not parse, or whose game slot is not an
    object, is left untouched and False is returned.
    """
    cfg_dir = _get_games_config_dir()
    if not cfg_dir:
        return False
    cfg_dir.mkdir(parents=True, exist_ok=True)
    cfg_file = _config_file_for(app_id, cfg_dir)

    # Fail closed (same contract as vdf_config._load_vdf_strict): a present
    # but unparseable file means we refuse to write - the old "existing = {}"
    # fallback meant one toggle write destroyed every other Heroic setting.
    existing: dict[str, Any] = {}
    if cfg_file.exists():
        try:
            with open(cfg_file, encoding="utf-8") as f:
                loaded = json.load(f)
        except (json.JSONDecodeError, OSError):
            return False
        if not isinstance(loaded, dict):
            return False
        existing = loaded

    block = existing.get(app_id, {})
    if not isinstance(block, dict):
        return False
    block.update(config)
    for key in remove:
        block.pop(key, None)
    existing[app_id] = block

    try:
        atomic_write_text(cfg_file, json.dumps(existing, indent=2))
        return True
    except OSError:
        return False


# --------------------------------------------------------------------------- #
# reading what Heroic would use
# --------------------------------------------------------------------------- #

def _str(value: object, default: str = "") -> str:
    if value is None:
        return default
    if not isinstance(value, str):
        raise _Shape
    return value


def _bool(value: object) -> bool:
    if not isinstance(value, bool):
        raise _Shape
    return value


def _wine(value: object) -> HeroicWine | None:
    """A ``wineVersion`` value. ``{}`` (Heroic's "none") and a missing key are None."""
    if value is None or value == {}:
        return None
    if not isinstance(value, dict):
        raise _Shape
    name, bin_, type_ = value.get("name"), value.get("bin"), value.get("type")
    if not (isinstance(name, str) and isinstance(bin_, str) and type_ in WINE_TYPES):
        raise _Shape
    return HeroicWine(
        name=name, bin=bin_, type=type_,
        wineserver=_str(value.get("wineserver")),
        lib=_str(value.get("lib")),
        lib32=_str(value.get("lib32")),
    )


def _env_list(value: object) -> tuple[tuple[str, str], ...]:
    if not isinstance(value, list):
        raise _Shape
    out: list[tuple[str, str]] = []
    for entry in value:
        if not isinstance(entry, dict):
            raise _Shape
        key, val = entry.get("key"), entry.get("value")
        if not isinstance(key, str) or not isinstance(val, str):
            raise _Shape
        out.append((key, val))
    return tuple(out)


def _wrapper_list(value: object) -> tuple[tuple[str, str], ...]:
    if not isinstance(value, list):
        raise _Shape
    out: list[tuple[str, str]] = []
    for entry in value:
        if not isinstance(entry, dict):
            raise _Shape
        exe = entry.get("exe")
        if not isinstance(exe, str):
            raise _Shape
        # Heroic reads a missing args as "" (``wrapperEntry.args ?? ''``).
        out.append((exe, _str(entry.get("args"))))
    return tuple(out)


def _expand_home(path: str) -> str:
    # Heroic replaces the first "~" in a game's prefix with the home folder.
    return path.replace("~", str(Path.home()), 1) if "~" in path else path


def read_launch_settings(app_id: str) -> HeroicLaunchSettings | None:
    """The settings Heroic would launch this game with.

    None when they cannot be known: Heroic is not found, or the game's file
    or ``config.json`` exists but cannot be read or parsed, or a value has a
    shape Heroic does not write (one bad entry in a list is enough). The
    caller then says the settings could not be checked.
    """
    cfg_dir = _get_games_config_dir()
    if cfg_dir is None:
        return None
    defaults = _global_defaults(cfg_dir)
    if defaults is None:
        return None
    exists, block = _read_game_file(app_id, cfg_dir)
    if block is None:
        return None
    merged = {**defaults, **block}
    try:
        return HeroicLaunchSettings(
            env=_env_list(merged.get("enviromentOptions")),
            wrappers=_wrapper_list(merged.get("wrapperOptions")),
            launcher_args=_str(merged.get("launcherArgs")),
            wine=_wine(merged.get("wineVersion")),
            own_wine="wineVersion" in block,
            default_wine=_wine(defaults.get("wineVersion")),
            verbose_logs=_bool(merged.get("verboseLogs")),
            use_game_mode=_bool(merged.get("useGameMode")),
            show_mangohud=_bool(merged.get("showMangohud")),
            target_exe=_str(merged.get("targetExe")),
            wine_prefix=_expand_home(_str(merged.get("winePrefix"))),
            exists=exists,
        )
    except _Shape:
        return None


def get_heroic_game_config(app_id: str) -> HeroicGameConfig:
    """The settings card's view: each toggle as Heroic would use it.

    Lenient where ``read_launch_settings`` is strict: a value of an odd type
    is read for its truth, as Heroic's own code does, so the card still shows
    something. ``exists`` is False when the game has no usable file.
    """
    cfg_dir = _get_games_config_dir()
    if cfg_dir is None:
        return HeroicGameConfig(app_id=app_id, exists=False)
    defaults = _global_defaults(cfg_dir) or _factory_defaults(is_flatpak_root(cfg_dir.parent))
    exists, block = (_read_game_file(app_id, cfg_dir) if cfg_dir.exists() else (False, {}))
    usable = exists and block is not None
    raw: dict[str, Any] = {**defaults, **(block if usable else {})}

    wv_raw = raw.get("wineVersion")
    if not isinstance(wv_raw, dict):
        wv_raw = {}
    wine_version = HeroicWineVersion(
        name=str(wv_raw.get("name") or ""),
        bin=str(wv_raw.get("bin") or ""),
        wine_type=str(wv_raw.get("type") or ""),
    )

    def text(key: str) -> str:
        value = raw.get(key)
        return value if isinstance(value, str) else ""

    return HeroicGameConfig(
        app_id=app_id,
        exists=usable,
        wine_prefix=_expand_home(text("winePrefix")),
        wine_version=wine_version,
        enable_esync=bool(raw.get("enableEsync")),
        enable_fsync=bool(raw.get("enableFsync")),
        auto_install_dxvk=bool(raw.get("autoInstallDxvk")),
        auto_install_vkd3d=bool(raw.get("autoInstallVkd3d")),
        show_fps=bool(raw.get("showFps")),
        show_mangohud=bool(raw.get("showMangohud")),
        use_game_mode=bool(raw.get("useGameMode")),
        nvidia_prime=bool(raw.get("nvidiaPrime")),
        saves_path=text("savesPath"),
        target_exe=text("targetExe"),
    )


# --------------------------------------------------------------------------- #
# writing
# --------------------------------------------------------------------------- #

def _check_text(what: str, value: object) -> str:
    """``value`` as a string with no control character or line break in it."""
    if not isinstance(value, str):
        raise ValueError(f"{what} must be text")  # noqa: TRY004 - one error type for every rejected input
    for ch in value:
        if unicodedata.category(ch) == "Cc" or ch in "\u2028\u2029":
            raise ValueError(f"{what} contains a control character or line break")
    return value


def _validated_wine(wine: HeroicWine | Sequence[str]) -> HeroicWine:
    if not isinstance(wine, HeroicWine):
        if isinstance(wine, (str, bytes, Mapping)) or not 3 <= len(wine) <= 6:
            raise ValueError("a build is (name, bin, type[, wineserver, lib, lib32])")
        wine = HeroicWine(*wine)
    for label in ("name", "bin", "type", "wineserver", "lib", "lib32"):
        _check_text(f"build {label}", getattr(wine, label))
    if wine.type not in WINE_TYPES:
        raise ValueError(f"unknown build type: {wine.type!r}")
    if not wine.bin:
        raise ValueError("a build needs the path of its program")
    return wine


def _wine_value(wine: HeroicWine, current: object) -> dict[str, str]:
    """The ``wineVersion`` object to store for ``wine``.

    When the stored build is the same one (same name, program and type), the
    stored object is kept and only updated, so a field this module does not
    model survives.
    """
    value = {"bin": wine.bin, "name": wine.name, "type": wine.type}
    for label in ("wineserver", "lib", "lib32"):
        if getattr(wine, label):
            value[label] = getattr(wine, label)
    if isinstance(current, dict) and all(current.get(k) == value[k] for k in ("bin", "name", "type")):
        return {**current, **value}
    return value


# The parts of a game's launch settings write_launch_state can write, and their keys.
LAUNCH_PARTS = {"env": "enviromentOptions", "wrappers": "wrapperOptions", "launcher_args": "launcherArgs",
                "wine": "wineVersion"}


def write_launch_state(
    app_id: str,
    *,
    env: Iterable[tuple[str, str]],
    wrappers: Iterable[tuple[str, str]],
    launcher_args: str,
    wine: HeroicWine | Sequence[str] | None,
    parts: Iterable[str] | None = None,
) -> bool:
    """Write the game's environment, wrappers, launcher arguments and build.

    ``parts`` names which of them to write (keys of :data:`LAUNCH_PARTS`);
    None writes all four. A part not named is left in the file exactly as it
    is, so a setting the game takes from Heroic's global defaults stays
    inherited. ``wine=None`` removes the game's own ``wineVersion`` so Heroic's default
    build applies; a build writes it. Everything is checked before a byte is
    written, raising ValueError: environment names must match
    ``^[A-Za-z_][A-Za-z0-9_]*$`` and appear once, and no text may hold a NUL,
    a line break or another control character. Heroic hands these values to
    the game's process without a shell, but a variable or a wrapper still
    decides what runs, and a line break would not survive a round trip.

    Returns False when the file could not be read or written (it is then
    unchanged); every key this does not write is kept.
    """
    env_entries: list[dict[str, str]] = []
    seen: set[str] = set()
    for pair in env:
        key, value = pair
        _check_text("environment name", key)
        if not _ENV_KEY_RE.match(key):
            raise ValueError(f"not a valid environment name: {key!r}")
        if key in seen:
            raise ValueError(f"environment name set twice: {key}")
        seen.add(key)
        env_entries.append({"key": key, "value": _check_text(f"value of {key}", value)})

    wrapper_entries: list[dict[str, str]] = []
    for pair in wrappers:
        exe, args = pair
        wrapper_entries.append({
            "exe": _check_text("wrapper program", exe),
            "args": _check_text("wrapper arguments", args),
        })

    _check_text("launcher arguments", launcher_args)
    build = None if wine is None else _validated_wine(wine)
    chosen = set(LAUNCH_PARTS) if parts is None else set(parts)
    unknown = chosen - set(LAUNCH_PARTS)
    if unknown:
        raise ValueError(f"not a part of the launch settings: {sorted(unknown)}")

    full: dict[str, Any] = {"env": env_entries, "wrappers": wrapper_entries, "launcher_args": launcher_args}
    patch = {LAUNCH_PARTS[name]: value for name, value in full.items() if name in chosen}
    remove: tuple[str, ...] = ()
    if "wine" in chosen:
        if build is None:
            remove = ("wineVersion",)
        else:
            current = _read_config_file(app_id) or {}
            patch["wineVersion"] = _wine_value(build, current.get("wineVersion"))
    return _write_config_file(app_id, patch, remove)


def _derived_wine(name: str, bin_path: str, wine_type: str) -> HeroicWine:
    """The build as Heroic's own scan stores it (``compatibility_layers.ts``).

    A Wine build also records its ``wineserver`` (the file beside ``wine``,
    when it exists), ``lib32`` (``../lib``) and ``lib`` (``../lib64``), each
    only when present. Heroic's ``validWine`` needs the wineserver of a Wine
    build. A Proton build records only name, program and type.
    """
    wine = HeroicWine(name, bin_path, wine_type)
    if wine_type != "wine" or not bin_path:
        return wine
    folder = Path(bin_path).parent
    try:
        wineserver, lib32, lib = folder / "wineserver", folder.parent / "lib", folder.parent / "lib64"
        return HeroicWine(
            name, bin_path, wine_type,
            wineserver=str(wineserver) if wineserver.exists() else "",
            lib=str(lib) if lib.exists() else "",
            lib32=str(lib32) if lib32.exists() else "",
        )
    except OSError:
        return wine


def set_heroic_wine_version(app_id: str, name: str, bin_path: str, wine_type: str) -> bool:
    """Make ``name`` the game's own Wine or Proton build; False when it cannot be written."""
    try:
        build = _validated_wine(_derived_wine(name, bin_path, wine_type))
    except ValueError:
        return False
    current = _read_config_file(app_id) or {}
    return _write_config_file(app_id, {"wineVersion": _wine_value(build, current.get("wineVersion"))})


def set_heroic_toggles(
    app_id: str,
    enable_esync: bool | None = None,
    enable_fsync: bool | None = None,
    auto_install_dxvk: bool | None = None,
    auto_install_vkd3d: bool | None = None,
    show_mangohud: bool | None = None,
    use_game_mode: bool | None = None,
    nvidia_prime: bool | None = None,
) -> bool:
    patch: dict[str, Any] = {}
    if enable_esync is not None:
        patch["enableEsync"] = enable_esync
    if enable_fsync is not None:
        patch["enableFsync"] = enable_fsync
    if auto_install_dxvk is not None:
        patch["autoInstallDxvk"] = auto_install_dxvk
    if auto_install_vkd3d is not None:
        patch["autoInstallVkd3d"] = auto_install_vkd3d
    if show_mangohud is not None:
        patch["showMangohud"] = show_mangohud
    if use_game_mode is not None:
        patch["useGameMode"] = use_game_mode
    if nvidia_prime is not None:
        patch["nvidiaPrime"] = nvidia_prime
    if not patch:
        return True
    return _write_config_file(app_id, patch)


@dataclass
class HeroicWineVersionInfo:
    name: str
    bin: str
    wine_type: str  # "wine" | "proton"


def list_heroic_wine_versions() -> list[HeroicWineVersionInfo]:
    root = resolve_heroic_root()
    if not root:
        return []

    versions: list[HeroicWineVersionInfo] = []

    for subdir, wtype in [("tools/wine", "wine"), ("tools/proton", "proton")]:
        tools_dir = root / subdir
        if not tools_dir.exists():
            continue
        for item in sorted(tools_dir.iterdir()):
            if not item.is_dir():
                continue
            bin_path = item / "bin" / ("wine" if wtype == "wine" else "proton")
            if not bin_path.exists() and wtype == "proton":
                bin_path = item / "proton"
            if not bin_path.exists():
                bin_path = item / "bin" / "wine"
            versions.append(HeroicWineVersionInfo(
                name=item.name,
                bin=str(bin_path),
                wine_type=wtype,
            ))

    return versions
