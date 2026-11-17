"""Apply a Diagnose fix to a game's Steam settings, and undo it.

:func:`plan` is pure: it works out, from a finding's actions and the game's
current settings, what the settings would become, without touching anything.
The dialog shows that before and after to the user, and only then calls
:func:`apply_change` with the very same plan.

The disk part keeps three promises:

- It never writes over something the user did not see. The settings are read
  again right before writing, and a plan made from older settings is refused.
- It never makes a change that cannot be undone. The snapshot is saved first;
  if that fails, nothing is written.
- It never leaves half a change behind. When the second of two writes fails,
  the first is put back. When even that fails, the snapshot stays, so Undo can
  still put the old settings back; a snapshot is only ever dropped once the
  files are read back as they were before the fix.

Paths are passed in, never looked up here, so tests run against VDF files in a
temporary folder.

A Heroic game has a second backend beside the Steam one, with the same
promises: :func:`plan_heroic` (pure), :func:`apply_heroic` and
:func:`undo_latest_heroic`. Its state is a :class:`HeroicState` (the game's
environment list, wrapper list, launcher arguments and own build), read with
``heroic_config.read_launch_settings`` and written only through
``heroic_config.write_launch_state``, which checks every value before it
writes a byte. Where each action lands is the contract's table "Where an
action lands" (``docs/fix-pack.md``). Lutris games are never written.
"""

from __future__ import annotations

import shlex
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from . import heroic_config, snapshots
from .compat_tool import read_compat_tool, set_compat_tool
from .fix_pack import (
    _ENV_VALUE_RE,
    _FORBIDDEN_PREFIX,
    _FORBIDDEN_VARS,
    _GAME_ARG_RE,
    _KEY_RE,
    _WORD_RE,
    Action,
    env_key_problem,
)
from .launch_merge import (
    COMMAND,
    add_command,
    add_game_arg,
    merge_launch_snippet,
    remove_word,
    set_env,
    single_command,
    unset_env,
)
from .snapshots import GameState, HeroicSnapshot, HeroicState, Snapshot
from .vdf_config import read_launch_options, set_launch_options

_BAD_CHARS = ("\n", "\r", "\x00")

_VALUE_REFUSED = (
    "The value has characters ProtonShift will not write into launch options for you, "
    "so add it by hand if you want it."
)
_KEY_REFUSED = "{key} is not a variable name ProtonShift can set, so add it by hand if you want it."
_LOADER_REFUSED = (
    "{key} decides what code the game loads, so ProtonShift will not change it for you. "
    "Add it by hand if you are sure."
)
_FAMILY_REFUSED = (
    "{key} is not one of the variables ProtonShift sets for you, so add it by hand if you want it."
)
_QUOTE_REFUSED = (
    "The value has a single quote, which ProtonShift cannot write safely into launch options, "
    "so add it by hand if you want it."
)
_COMMAND_REFUSED = (
    "The value contains %command%, which Steam would replace with the game's command line, "
    "so add it by hand if you want it."
)
_UNKNOWN_ACTION = "ProtonShift does not know how to make this change for you."
_LINE_BREAK = "The new launch options would contain a line break, which Steam cannot store."
_STATE_MOVED = "The settings changed since the check. Run Diagnose again."
_UNREADABLE = "Steam's settings for this game could not be read, so nothing was changed."


@dataclass(frozen=True)
class Change:
    before: GameState | HeroicState
    after: GameState | HeroicState
    manual: tuple[str, ...]  # instructions from manual actions, in order
    blocked: str  # "" or a plain reason why this cannot be applied automatically

    @property
    def changed(self) -> bool:
        return self.after != self.before

    @property
    def rows(self) -> tuple[tuple[str, str, str], ...]:
        """``(label, before, after)`` per setting that changes, as plain text a player can read.

        Steam: "Launch options", "Proton build". Heroic: "Environment",
        "Wrappers", "Game arguments", "Wine or Proton build". Only rows whose
        before and after differ, so a plan that changes nothing has none. The
        preview shows exactly these.
        """
        return display_rows(self.before, self.after)


@dataclass(frozen=True)
class ApplyResult:
    ok: bool
    message: str  # plain sentence for the user
    snapshot_id: str  # "" when nothing was recorded
    state: GameState | None  # the state now on disk, when known
    # The launch options on disk differ from what they were before this call.
    # The launch options editor reloads its text only then, so a fix that
    # changed only the Proton build keeps the user's unsaved edits.
    launch_changed: bool = False
    # Undo refused because the settings were changed after the fix.
    conflict: bool = False


# --------------------------------------------------------------------------- #
# planning
# --------------------------------------------------------------------------- #

def _key_problem(key: str, *, setting: bool, user: bool) -> str:
    if not isinstance(key, str) or not _KEY_RE.fullmatch(key):
        return _KEY_REFUSED.format(key=key or "The name")
    if user:
        # docs/fix-pack.md, "User fixes": the user's own fix may name any
        # variable; it is their text on their machine.
        return ""
    # The pack loader already refuses these. Checked again here so a pack
    # action that reached the plan some other way still cannot set them.
    if key in _FORBIDDEN_VARS or key.startswith(_FORBIDDEN_PREFIX):
        return _LOADER_REFUSED.format(key=key)
    if env_key_problem(key, setting=setting):
        return _FAMILY_REFUSED.format(key=key)
    return ""


def _value_problem(value: object, *, user: bool) -> str:
    if not isinstance(value, str):
        return _VALUE_REFUSED
    # Steam substitutes %command% wherever it appears, quoted or not.
    if COMMAND in value:
        return _COMMAND_REFUSED if user else _VALUE_REFUSED
    if user:
        # Anything else is written single-quoted (launch_merge.env_word); a
        # quote would end the quoting. Line breaks are refused by plan().
        return _QUOTE_REFUSED if "'" in value else ""
    return "" if _ENV_VALUE_RE.fullmatch(value) else _VALUE_REFUSED


def _user_snippet(text: str, value: str) -> str:
    # The contract: a user's launch_arg with %command% is merged like any
    # snippet; without it, it is game arguments (merge_launch_snippet alone
    # would put it in front of the game).
    snippet = value if COMMAND in value else f"{COMMAND} {value}"
    return merge_launch_snippet(text, snippet)


def _step(action: Action, text: str, user: bool) -> tuple[str, str]:
    """``(new_text, refusal)`` for one launch-options action."""
    kind = action.type
    if kind in ("env", "unset_env"):
        problem = _key_problem(action.key, setting=kind == "env", user=user)
        if problem:
            return text, problem
        if kind == "unset_env":
            return unset_env(text, action.key), ""
        problem = _value_problem(action.value, user=user)
        if problem:
            return text, problem
        return set_env(text, action.key, action.value), ""
    if kind == "game_arg":
        if not isinstance(action.value, str) or not _GAME_ARG_RE.fullmatch(action.value):
            return text, _VALUE_REFUSED
        return add_game_arg(text, action.value), ""
    if kind == "remove_word":
        if not isinstance(action.value, str) or not _WORD_RE.fullmatch(action.value):
            return text, _VALUE_REFUSED
        return remove_word(text, action.value), ""
    simple: dict[str, Callable[[str], str]] = {"single_command": single_command, "add_command": add_command}
    if kind in simple:
        return simple[kind](text), ""
    if kind == "user_snippet" and user:
        if not isinstance(action.value, str) or not action.value.strip():
            return text, _VALUE_REFUSED
        return _user_snippet(text, action.value.strip()), ""
    return text, _UNKNOWN_ACTION


def plan(actions: Sequence[Action], state: GameState, *, user: bool = False) -> Change:
    """What ``actions`` would do to ``state``. Pure: nothing is read or written.

    Actions apply in order. A blocked plan changes nothing (``after`` is
    ``before``), but still lists every manual instruction so the user can
    follow them by hand.

    ``user`` is True for the user's own fix (a finding of origin ``"user"``).
    Only then may an ``env`` action name any variable and carry any value
    that single quotes make safe, and only then is ``user_snippet`` allowed;
    everything else is held to the fix pack's limits, whatever produced it.
    """
    text, tool = state.launch_options, state.compat_tool
    manual: list[str] = []
    blocked = ""
    for action in actions:
        if action.type == "manual":
            manual.append(action.text)
            continue
        if blocked:
            continue
        if action.type == "default_proton":
            tool = ""
            continue
        # Splitting would quietly turn a bare line break into a space; the user
        # should see the value refused rather than changed.
        if any(ch in str(action.value) + str(action.key) for ch in _BAD_CHARS):
            blocked = _LINE_BREAK
            continue
        text, blocked = _step(action, text, user)
    if not blocked and any(ch in text or ch in tool for ch in _BAD_CHARS):
        blocked = _LINE_BREAK
    after = state if blocked else GameState(launch_options=text, compat_tool=tool)
    return Change(before=state, after=after, manual=tuple(manual), blocked=blocked)


# --------------------------------------------------------------------------- #
# display
# --------------------------------------------------------------------------- #

STEAM_DEFAULT_LABEL = "Steam's default"
HEROIC_DEFAULT_LABEL = "Heroic's default"


def _words_text(words: Sequence[str]) -> str:
    return "  ".join(w for w in words if w)


def _env_text(env: Sequence[tuple[str, str]]) -> str:
    return _words_text([f"{k}={v}" for k, v in env])


def _wrappers_text(wrappers: Sequence[tuple[str, str]]) -> str:
    return _words_text([f"{exe} {args}".strip() for exe, args in wrappers])


def _wine_text(wine: heroic_config.HeroicWine | None) -> str:
    if wine is None:
        return HEROIC_DEFAULT_LABEL
    return wine.name or wine.bin


def display_rows(before: GameState | HeroicState, after: GameState | HeroicState) -> tuple[tuple[str, str, str], ...]:
    """The rows :attr:`Change.rows` describes, for any pair of states of one kind: only those that differ."""
    rows: list[tuple[str, str, str]] = []
    if isinstance(before, HeroicState) and isinstance(after, HeroicState):
        if before.env != after.env:
            rows.append(("Environment", _env_text(before.env), _env_text(after.env)))
        if before.wrappers != after.wrappers:
            rows.append(("Wrappers", _wrappers_text(before.wrappers), _wrappers_text(after.wrappers)))
        if before.launcher_args != after.launcher_args:
            rows.append(("Game arguments", before.launcher_args.strip(), after.launcher_args.strip()))
        if before.wine != after.wine:
            rows.append(("Wine or Proton build", _wine_text(before.wine), _wine_text(after.wine)))
    elif isinstance(before, GameState) and isinstance(after, GameState):
        if before.launch_options != after.launch_options:
            rows.append(("Launch options", before.launch_options, after.launch_options))
        if before.compat_tool != after.compat_tool:
            rows.append(("Proton build", before.compat_tool or STEAM_DEFAULT_LABEL,
                         after.compat_tool or STEAM_DEFAULT_LABEL))
    return tuple(rows)


# --------------------------------------------------------------------------- #
# planning for a Heroic game
# --------------------------------------------------------------------------- #

_HEROIC_STEAM_ONLY = "This change is for Steam's launch options and does not apply to a Heroic game."
_HEROIC_ARGS_UNREADABLE = (
    "The game's arguments in Heroic have a quote that is not closed, so ProtonShift cannot tell where one "
    "argument ends. Add the switch by hand in Heroic if you want it."
)
_HEROIC_ENV_TWICE = (
    "The game's environment list in Heroic names {key} twice, which ProtonShift will not guess its way "
    "around. Remove one of them in Heroic first."
)
_HEROIC_STEAM_ACTIONS = frozenset({"single_command", "add_command", "user_snippet"})
_HEROIC_VALUE_REFUSED = (
    "The value has characters ProtonShift will not write into the game's settings for you, "
    "so add it by hand in Heroic if you want it."
)


def _heroic_step(action: Action, state: HeroicState) -> tuple[HeroicState, str]:
    """``(new_state, refusal)`` for one action on a Heroic game."""
    kind = action.type
    if kind in ("env", "unset_env"):
        problem = _key_problem(action.key, setting=kind == "env", user=False)
        if problem:
            return state, problem
        if kind == "unset_env":
            return HeroicState(tuple(p for p in state.env if p[0] != action.key), state.wrappers,
                               state.launcher_args, state.wine), ""
        problem = _value_problem(action.value, user=False)
        if problem:
            return state, problem
        if any(k == action.key for k, _ in state.env):
            env = tuple((k, action.value if k == action.key else v) for k, v in state.env)
        else:
            env = (*state.env, (action.key, action.value))
        return HeroicState(env, state.wrappers, state.launcher_args, state.wine), ""
    if kind == "game_arg":
        if not isinstance(action.value, str) or not _GAME_ARG_RE.fullmatch(action.value):
            return state, _VALUE_REFUSED
        try:
            words = shlex.split(state.launcher_args)
        except ValueError:
            return state, _HEROIC_ARGS_UNREADABLE
        if action.value in words:
            return state, ""
        args = f"{state.launcher_args.rstrip()} {action.value}".strip()
        return HeroicState(state.env, state.wrappers, args, state.wine), ""
    if kind == "remove_word":
        if not isinstance(action.value, str) or not _WORD_RE.fullmatch(action.value):
            return state, _VALUE_REFUSED
        kept = tuple(w for w in state.wrappers if w[0].strip().rsplit("/", 1)[-1] != action.value)
        return HeroicState(state.env, kept, state.launcher_args, state.wine), ""
    if kind == "default_proton":
        return HeroicState(state.env, state.wrappers, state.launcher_args, None), ""
    if kind in _HEROIC_STEAM_ACTIONS:
        return state, _HEROIC_STEAM_ONLY
    return state, _UNKNOWN_ACTION


def _has_bad_chars(state: HeroicState) -> bool:
    texts = [state.launcher_args, *(t for pair in (*state.env, *state.wrappers) for t in pair)]
    return any(ch in t for t in texts for ch in _BAD_CHARS)


def plan_heroic(actions: Sequence[Action], state: HeroicState) -> Change:
    """What ``actions`` would do to a Heroic game's ``state``. Pure: nothing is read or written.

    Held to the fix pack's limits whatever produced the actions (there are no
    user fixes for Heroic games). A blocked plan changes nothing and still
    lists every manual instruction. An action that would change nothing adds
    nothing, so a plan of only such actions is not ``changed``.
    """
    current = state
    manual: list[str] = []
    blocked = ""
    keys = [k for k, _ in state.env]
    twice = next((k for k in keys if keys.count(k) > 1), None)
    for action in actions:
        if action.type == "manual":
            manual.append(action.text)
            continue
        if blocked:
            continue
        if action.type in ("env", "unset_env") and twice is not None:
            # write_launch_state refuses a list naming a variable twice; say so up front.
            blocked = _HEROIC_ENV_TWICE.format(key=twice)
            continue
        if any(ch in str(action.value) + str(action.key) for ch in _BAD_CHARS):
            blocked = _VALUE_REFUSED
            continue
        current, blocked = _heroic_step(action, current)
    if blocked == _VALUE_REFUSED:
        blocked = _HEROIC_VALUE_REFUSED
    if not blocked and current != state and _has_bad_chars(current):
        blocked = "The game's settings in Heroic hold a line break, which ProtonShift will not write back."
    after = state if blocked else current
    return Change(before=state, after=after, manual=tuple(manual), blocked=blocked)


def plan_for(actions: Sequence[Action], state: GameState | HeroicState, *, user: bool = False) -> Change:
    """:func:`plan` or :func:`plan_heroic`, by the kind of ``state``."""
    if isinstance(state, HeroicState):
        if user:
            return Change(state, state, tuple(a.text for a in actions if a.type == "manual"),
                          "Your own fixes are for Steam games only.")
        return plan_heroic(actions, state)
    return plan(actions, state, user=user)


# --------------------------------------------------------------------------- #
# disk
# --------------------------------------------------------------------------- #

def read_state(localconfig: Path | None, config_vdf: Path | None, app_id: str) -> GameState | None:
    """The game's launch options and Proton build as Steam has them, or None.

    None when either file is missing or cannot be parsed. A missing file is
    refused too: writing would create a new one in a place Steam may not read,
    and the user would see a fix that did nothing.
    """
    if localconfig is None or config_vdf is None:
        return None
    try:
        if not localconfig.is_file() or not config_vdf.is_file():
            return None
        ok_lo, options = read_launch_options(localconfig, app_id)
        ok_ct, tool = read_compat_tool(config_vdf, app_id)
    except Exception:  # noqa: BLE001 - an unreadable config is an answer, not a crash
        return None
    if not (ok_lo and ok_ct and isinstance(options, str) and isinstance(tool, str)):
        return None
    return GameState(launch_options=options, compat_tool=tool)


def _safe(write: Callable[[], bool]) -> bool:
    try:
        return bool(write())
    except Exception:  # noqa: BLE001 - a write that raised did not happen as far as the caller knows
        return False


def _shown(text: str) -> str:
    return f'"{text}"' if text else "empty"


def _write(
    localconfig: Path,
    config_vdf: Path,
    app_id: str,
    current: GameState,
    target: GameState,
    *,
    unchanged: str,
) -> str:
    """Move the files from ``current`` to ``target``. ``""`` on success, else a sentence for the user.

    ``unchanged`` finishes the sentence when nothing ended up changed
    ("nothing was changed", "the fix is still in place").
    """
    write_lo = target.launch_options != current.launch_options
    write_ct = target.compat_tool != current.compat_tool
    if write_lo and not _safe(lambda: set_launch_options(localconfig, app_id, target.launch_options)):
        return f"Steam's launch options could not be written, so {unchanged}."
    if write_ct and not _safe(lambda: set_compat_tool(config_vdf, app_id, target.compat_tool)):
        if not write_lo:
            return f"Steam's Proton setting could not be written, so {unchanged}."
        if _safe(lambda: set_launch_options(localconfig, app_id, current.launch_options)):
            return ("Steam's Proton setting could not be written, so the launch options were put back "
                    f"as they were and {unchanged}.")
        return ("Steam's Proton setting could not be written, and the launch options could not be put "
                f"back either. They are now {_shown(target.launch_options)}; they were "
                f"{_shown(current.launch_options)}.")
    return ""


def apply_change(
    localconfig: Path | None,
    config_vdf: Path | None,
    app_id: str,
    change: Change,
    *,
    label: str,
    finding_id: str,
) -> ApplyResult:
    """Write ``change.after`` to Steam's files, after saving a snapshot to undo it."""
    if change.blocked:
        return ApplyResult(False, change.blocked, "", None)
    if not change.changed:
        return ApplyResult(False, "This fix would not change anything.", "", None)
    current = read_state(localconfig, config_vdf, app_id)
    if current is None or localconfig is None or config_vdf is None:
        return ApplyResult(False, _UNREADABLE, "", None)
    if current != change.before:
        return ApplyResult(False, _STATE_MOVED, "", current)
    try:
        snap = snapshots.record(app_id, label, finding_id, change.before, change.after)
    except (OSError, ValueError):
        return ApplyResult(
            False, "ProtonShift could not save a way to undo this fix, so nothing was changed.", "", current,
        )

    failure = _write(localconfig, config_vdf, app_id, current, change.after, unchanged="nothing was changed")
    now = read_state(localconfig, config_vdf, app_id)
    moved = _launch_moved(current, now, change.after)
    if failure:
        if now == change.before:
            snapshots.drop(app_id, snap.id)
            return ApplyResult(False, failure, "", now, launch_changed=moved)
        # Half a change may be on disk and the snapshot is the only record of
        # the settings before it, so it stays.
        if failure.endswith("nothing was changed."):
            # The write said no, yet the files are not as they were: the
            # sentence must not claim otherwise.
            failure = "Steam's settings could not all be written, and they are no longer as they were."
        return ApplyResult(
            False, f"{failure} Use Undo in Diagnose to put the old settings back.", snap.id, now,
            launch_changed=moved,
        )

    if now != change.after:
        # The undo point stays: whatever did land can still be put back with Undo.
        return ApplyResult(
            False,
            "The fix was written, but Steam's files do not show it now. Close Steam and run Diagnose again.",
            snap.id, now, launch_changed=moved,
        )
    return ApplyResult(True, "The fix was applied. You can undo it from Diagnose.", snap.id, now,
                       launch_changed=moved)


def _launch_moved(old: GameState, now: GameState | None, target: GameState) -> bool:
    """Whether the launch options on disk changed from ``old``.

    When the files cannot be read back, a launch-options write that was
    attempted counts as a change.
    """
    if now is None:
        return target.launch_options != old.launch_options
    return now.launch_options != old.launch_options


def _only_fix_values(current: GameState, snap: Snapshot) -> bool:
    """True when every setting is either as before the fix or as the fix left it.

    Such a state holds nothing anyone wrote after the fix, so putting
    ``before`` back loses nothing. It is also what a half-finished apply or
    undo leaves (the launch options written, the Proton build not), which Undo
    must be able to finish without asking.
    """
    return (current.launch_options in (snap.before.launch_options, snap.after.launch_options)
            and current.compat_tool in (snap.before.compat_tool, snap.after.compat_tool))


def undo_latest(
    localconfig: Path | None,
    config_vdf: Path | None,
    app_id: str,
    *,
    force: bool = False,
) -> ApplyResult:
    """Put back the settings from before the latest fix, then forget that fix.

    When the settings were changed after the fix was applied, Undo would
    overwrite those changes, so it refuses unless ``force`` is set (the result
    then has ``conflict``). A setting that is as before the fix or as the fix
    left it is not a later change. The result's ``snapshot_id`` is the
    snapshot Undo acted on; it is dropped only when the settings are read back
    as they were before the fix.
    """
    snap = snapshots.latest(app_id)
    if snap is None:
        return ApplyResult(False, "There is no fix to undo for this game.", "", None)
    current = read_state(localconfig, config_vdf, app_id)
    if current is None or localconfig is None or config_vdf is None:
        return ApplyResult(False, _UNREADABLE, snap.id, None)
    if current == snap.before:
        snapshots.drop(app_id, snap.id)
        return ApplyResult(
            True, "The settings were already back to how they were before the fix.", snap.id, current,
        )
    if not force and not _only_fix_values(current, snap):
        message = (
            "The settings were changed after the fix was applied, so Undo would overwrite those changes. "
            f"The launch options are now {_shown(current.launch_options)}; before the fix they were "
            f"{_shown(snap.before.launch_options)}."
        )
        if current.compat_tool != snap.before.compat_tool:
            message += (f" The Proton build is now {_shown(current.compat_tool)}; before the fix it was "
                        f"{_shown(snap.before.compat_tool)}.")
        return ApplyResult(False, message, snap.id, current, conflict=True)

    failure = _write(
        localconfig, config_vdf, app_id, current, snap.before, unchanged="the fix is still in place",
    )
    now = read_state(localconfig, config_vdf, app_id)
    moved = _launch_moved(current, now, snap.before)
    if failure:
        # Never dropped here: the snapshot is the only record of "before".
        if failure.endswith("the fix is still in place.") and now != snap.after:
            failure = ("Steam's settings could not all be written, so the fix is only partly undone. "
                       "Try Undo again.")
        return ApplyResult(False, failure, snap.id, now, launch_changed=moved)
    if now != snap.before:
        return ApplyResult(
            False,
            "The old settings were written, but Steam's files do not show them now. "
            "Close Steam and try Undo again.",
            snap.id, now, launch_changed=moved,
        )
    snapshots.drop(app_id, snap.id)
    return ApplyResult(True, "The fix was undone.", snap.id, now, launch_changed=moved)


def undo_available(app_id: str) -> Snapshot | None:
    """The fix Undo would take back, or None when there is none."""
    return snapshots.latest(app_id)


# --------------------------------------------------------------------------- #
# Heroic: disk
# --------------------------------------------------------------------------- #

_HEROIC_UNREADABLE = "Heroic's settings for this game could not be read, so nothing was changed."
_HEROIC_BAD_ID = (
    "ProtonShift cannot keep a way to undo changes for this game's id, so it does not change its settings. "
    "Copy the change and make it in Heroic instead."
)
_HEROIC_NOT_WRITTEN = "Heroic's settings file for this game could not be written, so {unchanged}."
_HEROIC_REFUSED = "Heroic's settings for this game hold something ProtonShift will not write back, so {unchanged}."

Reader = Callable[[str], "HeroicState | None"]
Writer = Callable[..., bool]


def heroic_state(settings: heroic_config.HeroicLaunchSettings | None) -> HeroicState | None:
    """The part of a Heroic game's settings a fix may change, or None when it is not known.

    None too when the game's own block holds an empty build (``{}``): writing
    it back would remove it, which is not the same setting.
    """
    if settings is None:
        return None
    if settings.own_wine and settings.wine is None:
        return None
    return HeroicState(
        env=tuple(settings.env),
        wrappers=tuple(settings.wrappers),
        launcher_args=settings.launcher_args,
        wine=settings.wine if settings.own_wine else None,
    )


def read_heroic_state(app_id: str) -> HeroicState | None:
    """The Heroic game's state as it is on disk now, or None when it cannot be read."""
    try:
        return heroic_state(heroic_config.read_launch_settings(app_id))
    except Exception:  # noqa: BLE001 - an unreadable file is an answer, not a crash
        return None


def heroic_parts(a: HeroicState | None, b: HeroicState) -> tuple[str, ...]:
    """The parts of the settings that differ between ``a`` and ``b`` (all of them when ``a`` is unknown).

    Names as ``heroic_config.LAUNCH_PARTS`` has them. Only these are written,
    so a setting the game inherits from Heroic's defaults is not turned into
    the game's own copy.
    """
    names = ("env", "wrappers", "launcher_args", "wine")
    if a is None:
        return names
    return tuple(n for n in names if getattr(a, n) != getattr(b, n))


def _heroic_write(app_id: str, target: HeroicState, *, unchanged: str, write: Writer,
                  parts: Sequence[str]) -> str:
    """Write the ``parts`` of ``target``. ``""`` on success, else a sentence for the user."""
    if not parts:
        return ""
    try:
        ok = write(app_id, env=target.env, wrappers=target.wrappers, launcher_args=target.launcher_args,
                   wine=target.wine, parts=tuple(parts))
    except ValueError:
        return _HEROIC_REFUSED.format(unchanged=unchanged)
    except Exception:  # noqa: BLE001 - a write that raised did not happen as far as the caller knows
        ok = False
    return "" if ok else _HEROIC_NOT_WRITTEN.format(unchanged=unchanged)


def apply_heroic(
    app_id: str,
    change: Change,
    *,
    label: str,
    finding_id: str,
    read: Reader = read_heroic_state,
    write: Writer = heroic_config.write_launch_state,
) -> ApplyResult:
    """Write ``change.after`` to a Heroic game's settings, after saving a snapshot to undo it.

    Only the parts that differ between ``before`` and ``after`` are written
    (a rollback or an Undo: those that differ between the file and what they
    put back); the read-back still compares the whole state.
    The same order and guarantees as :func:`apply_change`: the state is read
    again and a plan made from older settings is refused (``conflict``); the
    snapshot is saved before anything is written; the file is read back and
    must equal ``after``. When it does not, ``before`` is written back, and
    the snapshot is dropped only when the file then reads as ``before``.
    ``launch_changed`` is True when the settings on disk moved at all.
    """
    if change.blocked:
        return ApplyResult(False, change.blocked, "", None)
    before, after = change.before, change.after
    if not (isinstance(before, HeroicState) and isinstance(after, HeroicState)):
        return ApplyResult(False, _UNKNOWN_ACTION, "", None)
    if not change.changed:
        return ApplyResult(False, "This fix would not change anything.", "", None)
    if not snapshots.heroic_id_ok(app_id):
        return ApplyResult(False, _HEROIC_BAD_ID, "", None)
    current = read(app_id)
    if current is None:
        return ApplyResult(False, _HEROIC_UNREADABLE, "", None)
    if current != before:
        return ApplyResult(False, _STATE_MOVED, "", current, conflict=True)
    try:
        snap = snapshots.record_heroic(app_id, label, finding_id, before, after)
    except (OSError, ValueError):
        return ApplyResult(
            False, "ProtonShift could not save a way to undo this fix, so nothing was changed.", "", current,
        )

    failure = _heroic_write(app_id, after, unchanged="nothing was changed", write=write,
                            parts=heroic_parts(before, after))
    now = read(app_id)
    if not failure and now == after:
        return ApplyResult(True, "The fix was applied. You can undo it from Diagnose.", snap.id, now,
                           launch_changed=True)
    if now != before:
        # Put the old settings back: a fix that did not land as planned is not kept.
        undo_parts = heroic_parts(now, before) if now is not None else heroic_parts(after, before)
        _heroic_write(app_id, before, unchanged="nothing was changed", write=write, parts=undo_parts)
        now = read(app_id)
    if now == before:
        snapshots.drop_heroic(app_id, snap.id)
        message = failure or ("The fix was written, but Heroic's settings did not read back as planned, so "
                              "the old settings were put back. Close Heroic and run Diagnose again.")
        return ApplyResult(False, message, "", now, launch_changed=False)
    # The snapshot is the only record of the settings before the fix, so it stays.
    return ApplyResult(
        False,
        "Heroic's settings for this game could not be put back as they were. "
        "Close Heroic, then use Undo in Diagnose.",
        snap.id, now, launch_changed=True,
    )


def undo_latest_heroic(
    app_id: str,
    *,
    force: bool = False,
    read: Reader = read_heroic_state,
    write: Writer = heroic_config.write_launch_state,
) -> ApplyResult:
    """Put back a Heroic game's settings from before the latest fix, then forget that fix.

    When the settings are not as the fix left them, Undo would overwrite
    later changes, so it refuses with ``conflict`` unless ``force``. The
    snapshot is dropped only when the settings read back as before the fix.
    """
    snap = snapshots.heroic_latest(app_id)
    if snap is None:
        return ApplyResult(False, "There is no fix to undo for this game.", "", None)
    current = read(app_id)
    if current is None:
        return ApplyResult(False, "Heroic's settings for this game could not be read, so the fix is still in place.",
                           snap.id, None)
    if current == snap.before:
        snapshots.drop_heroic(app_id, snap.id)
        return ApplyResult(
            True, "The settings were already back to how they were before the fix.", snap.id, current,
        )
    if not force and current != snap.after:
        rows = [r for r in display_rows(current, snap.before) if r[1] != r[2]]
        detail = " ".join(f"{label} is now {_shown(now)}; before the fix it was {_shown(old)}."
                          for label, now, old in rows)
        return ApplyResult(
            False,
            "The settings were changed after the fix was applied, so Undo would overwrite those changes. "
            + detail,
            snap.id, current, conflict=True,
        )
    failure = _heroic_write(app_id, snap.before, unchanged="the fix is still in place", write=write,
                            parts=heroic_parts(current, snap.before))
    now = read(app_id)
    if now == snap.before:
        snapshots.drop_heroic(app_id, snap.id)
        return ApplyResult(True, "The fix was undone.", snap.id, now, launch_changed=True)
    if failure:
        return ApplyResult(False, failure, snap.id, now, launch_changed=now != current)
    return ApplyResult(
        False,
        "The old settings were written, but Heroic's settings do not show them now. Close Heroic and try Undo again.",
        snap.id, now, launch_changed=now != current,
    )


def undo_available_heroic(app_id: str) -> HeroicSnapshot | None:
    """The Heroic fix Undo would take back, or None when there is none."""
    return snapshots.heroic_latest(app_id)
