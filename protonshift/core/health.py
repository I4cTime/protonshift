"""Library health: one state per game, from a Diagnose report, cheap enough for the whole library.

:func:`assess` turns a :class:`~protonshift.core.diagnose.Report` into a
:class:`Health`: ``attention`` (something about the game will stop it from
starting), ``look`` (something about it is probably the trouble), ``ok`` or
``unknown``. :func:`scan` gathers the machine once and assesses every game,
reporting each as it is done, so the library can fill in while it runs.

Three rules shape it, the same as everywhere in Diagnose:

- A finding about this computer (the Vulkan checks) is not about the game,
  so it never counts toward a game's state; the whole library would show it.
- A game whose own settings could not be read is ``unknown``, never ``ok``:
  a check that could not run is not a check that passed.
- A finding that rests on the log does not count once ProtonShift applied a
  fix to the game after the log was written: the log describes a run from
  before the fix. If nothing else is wrong then, the game is ``unknown``
  ("Not run since the last fix"), not ``ok``, since nobody has seen it run.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime

from . import diagnose, snapshots
from .diagnose import GameRef, Machine, Report

ATTENTION = "attention"
LOOK = "look"
OK = "ok"
UNKNOWN = "unknown"
STATES = (ATTENTION, LOOK, OK, UNKNOWN)

NOT_RUN_SINCE_FIX = "Not run since the last fix"
COULD_NOT_CHECK = "Could not check"


@dataclass(frozen=True)
class Health:
    state: str  # one of STATES
    blocking: int  # blocking findings about the game that count
    likely: int  # likely findings about the game that count
    headline: str  # one line for the library


def key(ref: GameRef) -> str:
    """The id a scan reports a game under: ``"<source>:<app_id>"``."""
    return f"{ref.source}:{ref.app_id}"


def _stale(report: Report, last_fix: datetime | None) -> bool:
    """A fix was applied after the log was last written."""
    if last_fix is None or report.log_modified_at is None:
        return False
    try:
        return last_fix.timestamp() > report.log_modified_at
    except (OverflowError, OSError, ValueError):
        return False


def assess(report: Report, *, last_fix: datetime | None = None) -> Health:
    """The game's health from its report.

    ``last_fix`` is when ProtonShift last applied a fix to this game (the
    newest snapshot's time, see :func:`last_fix_time`), or None.
    """
    if not report.settings_readable:
        return Health(UNKNOWN, 0, 0, report.settings_reason or COULD_NOT_CHECK)
    stale = _stale(report, last_fix)
    about_game = [f for f in report.findings if not f.about_pc and f.severity in ("blocking", "likely")]
    counted = [f for f in about_game if not (stale and f.from_log)]
    blocking = [f for f in counted if f.severity == "blocking"]
    likely = [f for f in counted if f.severity == "likely"]
    if blocking:
        headline = f"Won't start: {blocking[0].title}" if len(blocking) == 1 else \
            f"Won't start: {len(blocking)} problems"
        return Health(ATTENTION, len(blocking), len(likely), headline)
    if likely:
        headline = f"Worth a look: {likely[0].title}" if len(likely) == 1 else f"{len(likely)} things to look at"
        return Health(LOOK, 0, len(likely), headline)
    if len(counted) < len(about_game):
        # Only the old log said something was wrong, and the game has not run since the fix.
        return Health(UNKNOWN, 0, 0, NOT_RUN_SINCE_FIX)
    return Health(OK, 0, 0, "No problems found")


def _taken_at(text: str) -> datetime | None:
    try:
        when = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    return when if when.tzinfo is not None else None


def last_fix_time(ref: GameRef) -> datetime | None:
    """When ProtonShift last applied a fix to this game that is still recorded (its newest snapshot)."""
    if ref.source == "steam":
        snap = snapshots.latest(ref.app_id)
    elif ref.source == "heroic":
        snap = snapshots.heroic_latest(ref.app_id)
    else:
        return None  # shortcuts and Lutris games are never written
    return _taken_at(snap.taken_at) if snap is not None else None


def check(ref: GameRef, machine: Machine) -> Health:
    """One game's health against an already gathered machine; any error makes it ``unknown``."""
    try:
        return assess(diagnose.collect_game(ref, machine), last_fix=last_fix_time(ref))
    except Exception:  # noqa: BLE001 - one game that cannot be checked must not end the scan
        return Health(UNKNOWN, 0, 0, COULD_NOT_CHECK)


def scan(
    refs: Iterable[GameRef],
    *,
    machine: Machine | None = None,
    on_result: Callable[[str, Health], None],
    should_stop: Callable[[], bool] | None = None,
) -> int:
    """Assess every game in ``refs``, calling ``on_result(key(ref), health)`` after each.

    The machine is gathered once (unless given). An exception while checking
    one game makes that game ``unknown`` ("Could not check") and the scan
    goes on. ``should_stop`` is asked before each game; True ends the scan
    early. Returns how many games were reported.
    """
    if machine is None:
        machine = diagnose.gather_machine()
    done = 0
    for ref in refs:
        if should_stop is not None and should_stop():
            break
        on_result(key(ref), check(ref, machine))
        done += 1
    return done
