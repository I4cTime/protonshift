"""QObject bridge for fix pack updates: which pack Diagnose uses, and getting a newer one.

``core/fix_pack_updates.py`` does the work and ``docs/fix-pack.md``
("Distribution") is the contract. This controller only decides *when*:

- The user is asked once (the Diagnose dialog) whether ProtonShift may look
  for new fixes on its own. The answer is ``fixPackUpdates`` in
  ``~/.config/protonshift/settings.json``: ``true``, ``false`` or absent
  (never asked). Anything that is not a bool counts as absent.
- ``maybeCheck`` checks only after a yes, and only when the last attempt is a
  day old (``fix_pack_updates.due``). ``checkNow`` (Settings) always checks.

Every call into the core reads files or the network, so it runs on a worker
(``start_worker``) and reports back through a queued signal; the jobs run one
at a time, so a check and "Back to the built-in fixes" never race. The last
``status()`` is kept in fields: no property getter touches the disk.
``packChanged`` fires when a check or a reset changed the pack in use
(``app.py`` runs the library health scan again).
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from PySide6.QtCore import Property, QObject, Signal, Slot

from ..core import fix_pack_updates
from ..core.fsutil import atomic_write_text
from ._worker import start_worker

SETTING_KEY = "fixPackUpdates"
_CHECKS = ("now", "maybe")
CHECK_FAILED = "The check failed. Try again later."
RESET_FAILED = "Couldn't remove the downloaded fixes."


def _settings_path() -> Path:
    return Path.home() / ".config" / "protonshift" / "settings.json"


# --------------------------------------------------------------------------- #
# plain logic (tested in tests/test_fix_pack_ui_logic.py)
# --------------------------------------------------------------------------- #

def parse_choice(settings: Any) -> str:
    """``"on"``, ``"off"`` or ``"unset"`` from the settings map; a value that is not a bool was never an answer."""
    value = settings.get(SETTING_KEY) if isinstance(settings, dict) else None
    if value is True:
        return "on"
    if value is False:
        return "off"
    return "unset"


def checked_label(when: float | None, now: datetime | None = None) -> str:
    """The time of the last check on the user's clock ("today at 14:05"); "" when never checked."""
    if when is None:
        return ""
    try:
        moment = datetime.fromtimestamp(float(when)).astimezone()
    except (OverflowError, OSError, ValueError):
        return ""
    clock = moment.strftime("%H:%M")
    today = (now or datetime.now().astimezone()).date()
    if moment.date() == today:
        return f"today at {clock}"
    if moment.date() == today - timedelta(days=1):
        return f"yesterday at {clock}"
    return f"{moment.day} {moment.strftime('%b %Y')} at {clock}"


def pack_line(revision: str, origin: str, rules: int, skipped: int) -> str:
    """What Settings says about the pack in use; "" before it is known."""
    if not revision:
        return ""
    kind = "Downloaded fixes" if origin == "downloaded" else "Built-in fixes"
    noun = "fix" if rules == 1 else "fixes"
    line = f"{kind}, revision {revision}, {rules} {noun}."
    if skipped > 0:
        verb = "rule needs" if skipped == 1 else "rules need"
        line += f" {skipped} {verb} a newer ProtonShift and {'is' if skipped == 1 else 'are'} not used."
    return line


def status_map(status: fix_pack_updates.Status) -> dict[str, Any]:
    """A :class:`~protonshift.core.fix_pack_updates.Status` as plain values."""
    return {
        "revision": status.revision,
        "origin": status.origin,
        "rules": status.rules,
        "skipped": status.skipped,
        "last_check": status.last_check,
        "last_outcome": status.last_outcome,
        "last_message": status.last_message,
    }


class FixPackController(QObject):
    choiceChanged = Signal()
    stateChanged = Signal()  # revision / downloaded / rules / skipped / summary
    checkingChanged = Signal()
    lastChanged = Signal()  # lastChecked / lastOutcome / lastMessage
    # The pack in use changed after a check or a reset (another revision, or
    # downloaded <-> built-in). app.py runs the library health scan again.
    packChanged = Signal()

    _checkStarted = Signal()
    _jobDone = Signal(str, object, object)  # job, status map, outcome map | None
    _jobFailed = Signal(str, str)  # job, message

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._choice = parse_choice(self._read_settings())
        self._revision = ""
        self._origin = "bundled"
        self._rules = 0
        self._skipped = 0
        self._known = False  # a status has been read at least once
        self._last_time: float | None = None
        self._last_outcome = ""
        self._last_message = ""
        self._checking = False
        self._job = ""  # the job running on the worker, "" when idle
        self._pending: list[str] = []
        self._checkStarted.connect(self._on_check_started)
        self._jobDone.connect(self._on_job_done)
        self._jobFailed.connect(self._on_job_failed)

    # --- settings persistence (same idiom as protondb_controller) ---------------

    @staticmethod
    def _read_settings() -> dict:
        try:
            data = json.loads(_settings_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _save_choice(self) -> None:
        existing = self._read_settings()
        existing[SETTING_KEY] = self._choice == "on"
        try:
            atomic_write_text(_settings_path(), json.dumps(existing, indent=2))
        except OSError:
            pass

    # --- state --------------------------------------------------------------------

    @Property(str, notify=choiceChanged)
    def choice(self) -> str:
        """``"unset"`` (never asked), ``"on"`` or ``"off"``."""
        return self._choice

    @Property(str, notify=stateChanged)
    def revision(self) -> str:
        return self._revision

    @Property(bool, notify=stateChanged)
    def downloaded(self) -> bool:
        return self._origin == "downloaded"

    @Property(int, notify=stateChanged)
    def rules(self) -> int:
        return self._rules

    @Property(int, notify=stateChanged)
    def skipped(self) -> int:
        return self._skipped

    @Property(str, notify=stateChanged)
    def summary(self) -> str:
        """One line for Settings: built-in or downloaded, the revision, the number of fixes."""
        return pack_line(self._revision, self._origin, self._rules, self._skipped)

    @Property(bool, notify=checkingChanged)
    def checking(self) -> bool:
        return self._checking

    @Property(str, notify=lastChanged)
    def lastChecked(self) -> str:
        return checked_label(self._last_time)

    @Property(str, notify=lastChanged)
    def lastOutcome(self) -> str:
        """``updated``, ``current``, ``refused``, ``failed``, ``reset``; "" when never checked."""
        return self._last_outcome

    @Property(str, notify=lastChanged)
    def lastMessage(self) -> str:
        """One plain sentence about the last check. Show it as text, never as markup."""
        return self._last_message

    # --- slots --------------------------------------------------------------------

    @Slot(bool)
    def setAutomatic(self, value: bool) -> None:
        """Store the user's answer. Turning it on checks at once when a check is due."""
        choice = "on" if value else "off"
        if choice != self._choice:
            self._choice = choice
            self.choiceChanged.emit()
        self._save_choice()
        if choice == "on":
            self.maybeCheck()

    @Slot()
    def checkNow(self) -> None:
        """Check now, however recent the last check was."""
        if self._job == "now" or "now" in self._pending:
            return
        self._pending = [job for job in self._pending if job != "maybe"]
        self._queue("now")

    @Slot()
    def maybeCheck(self) -> None:
        """Check when the user said yes and the last attempt is a day old."""
        if self._choice != "on" or self._job in _CHECKS or any(job in _CHECKS for job in self._pending):
            return
        self._queue("maybe")

    @Slot()
    def useBuiltIn(self) -> None:
        """Delete the downloaded pack: Diagnose goes back to the one that came with the app."""
        self._queue("reset")

    @Slot()
    def refresh(self) -> None:
        """Read again which pack is in use and when it was last checked."""
        self._queue("refresh")

    # --- jobs, one at a time --------------------------------------------------------

    def _queue(self, job: str) -> None:
        if job in self._pending:
            return
        self._pending.append(job)
        if not self._job:
            self._start_next()

    def _start_next(self) -> None:
        while self._pending:
            job = self._pending.pop(0)
            if job == "maybe" and self._choice != "on":
                continue  # the answer changed to no while it waited
            self._job = job
            start_worker(self._work, job, on_error=lambda message, job=job: self._jobFailed.emit(job, message))
            return
        self._job = ""

    def _work(self, job: str) -> None:
        outcome: dict[str, Any] | None = None
        if job == "maybe" and not fix_pack_updates.due():
            job = "refresh"  # nothing to do but keep the fields current
        if job in _CHECKS:
            self._checkStarted.emit()
            when = time.time()
            result = fix_pack_updates.check(automatic=(job == "maybe"))
            outcome = {"outcome": result.outcome, "message": result.message, "time": when}
        elif job == "reset":
            removed = fix_pack_updates.reset()
            if removed:
                outcome = {"outcome": "reset", "message": "Back to the built-in fixes.", "time": None}
        status = status_map(fix_pack_updates.status())
        if job == "reset" and outcome is None and status["origin"] == "downloaded":
            outcome = {"outcome": "failed", "message": RESET_FAILED, "time": None}
        self._jobDone.emit(job, status, outcome)

    # --- GUI-thread handlers --------------------------------------------------------

    def _on_check_started(self) -> None:
        self._set_checking(True)

    def _on_job_done(self, job: str, status: dict, outcome: dict | None) -> None:
        before = (self._revision, self._origin)
        was_known = self._known
        self._revision = str(status.get("revision", ""))
        self._origin = "downloaded" if status.get("origin") == "downloaded" else "bundled"
        self._rules = int(status.get("rules", 0) or 0)
        self._skipped = int(status.get("skipped", 0) or 0)
        self._known = True
        self.stateChanged.emit()

        last = status.get("last_check")
        self._last_time = float(last) if isinstance(last, int | float) else None
        self._last_outcome = str(status.get("last_outcome", ""))
        self._last_message = str(status.get("last_message", ""))
        if outcome is not None:
            # The state file is written best effort; what this run saw wins.
            self._last_outcome = outcome["outcome"]
            self._last_message = outcome["message"]
            if self._last_time is None and outcome.get("time") is not None:
                self._last_time = float(outcome["time"])
        self.lastChanged.emit()

        self._set_checking(False)
        after = (self._revision, self._origin)
        if job != "refresh" and after != before and (was_known or (outcome or {}).get("outcome") == "updated"):
            self.packChanged.emit()
        self._start_next()

    def _on_job_failed(self, job: str, _message: str) -> None:
        if job in _CHECKS:
            self._last_time = time.time()
            self._last_outcome = "failed"
            self._last_message = CHECK_FAILED
            self.lastChanged.emit()
        elif job == "reset":
            self._last_outcome = "failed"
            self._last_message = RESET_FAILED
            self.lastChanged.emit()
        self._set_checking(False)
        self._start_next()

    def _set_checking(self, value: bool) -> None:
        if value != self._checking:
            self._checking = value
            self.checkingChanged.emit()
