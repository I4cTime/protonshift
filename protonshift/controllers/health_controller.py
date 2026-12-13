"""QObject bridge for library health: one state per game and the machine-level checks.

``scan`` checks the whole library on a worker thread with ``core.health.scan``
and hands the results to QML in batches (every :data:`BATCH_SIZE` games and
at the end), so a big library fills in while it runs without one signal per
game. A newer scan stops an older one (``should_stop``) and the older one's
late results are dropped by its token. ``rescan`` checks one game again, for
after a write; a result from a scan that started before that rescan does not
overwrite it.

The states live in their own map (``statuses``, keyed by ``health.key``), not
on the game dicts: changing one entry of ``library.games`` would re-emit the
whole list and re-run the selection handlers.

``pcChecks`` are the machine-level checks (Vulkan, 32-bit Vulkan) that every
game shares, for the System page and the library's "This PC" line.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import Any

from PySide6.QtCore import Property, QObject, Signal, Slot

from ..core import diagnose, health
from ._worker import start_worker

BATCH_SIZE = 25
_MARKED = (health.ATTENTION, health.LOOK)
_CHECK_STATES = ("ok", "problem", "unknown")


def health_row(h: health.Health) -> dict[str, Any]:
    """A :class:`~protonshift.core.health.Health` as plain values for QML."""
    return {"state": h.state, "blocking": h.blocking, "likely": h.likely, "headline": h.headline}


def check_row(check: Any) -> dict[str, str]:
    """A machine check as plain values for QML; a state it does not know becomes ``unknown``."""
    state = str(getattr(check, "state", "") or "")
    return {
        "id": str(getattr(check, "id", "") or ""),
        "state": state if state in _CHECK_STATES else "unknown",
        "title": str(getattr(check, "title", "") or ""),
        "detail": str(getattr(check, "detail", "") or ""),
        "fix": str(getattr(check, "fix", "") or ""),
    }


def attention_count(statuses: Mapping[str, Mapping[str, Any]]) -> int:
    """Games that will not start or are worth a look."""
    return sum(1 for row in statuses.values() if row.get("state") in _MARKED)


def problem_count(checks: Iterable[Mapping[str, Any]]) -> int:
    return sum(1 for c in checks if c.get("state") == "problem")


class Batcher:
    """Collects ``(key, row)`` results and hands them on ``size`` at a time, then the rest on ``flush``."""

    def __init__(self, emit: Callable[[dict[str, dict]], None], size: int = BATCH_SIZE) -> None:
        self._emit = emit
        self._size = max(1, size)
        self._pending: dict[str, dict] = {}

    def add(self, key: str, row: dict) -> None:
        self._pending[key] = row
        if len(self._pending) >= self._size:
            self.flush()

    def flush(self) -> None:
        if self._pending:
            batch, self._pending = self._pending, {}
            self._emit(batch)


def refs_from_rows(games: Iterable[Mapping[str, Any]]) -> list[diagnose.GameRef]:
    """Library rows as refs, skipping rows without an id."""
    refs = []
    for row in games or []:
        if isinstance(row, Mapping) and row.get("appId"):
            refs.append(diagnose.GameRef.from_row(row))
    return refs


class HealthController(QObject):
    statusesChanged = Signal()  # statuses / attentionCount
    scanningChanged = Signal()
    pcChanged = Signal()  # pcChecks / pcProblemCount / pcChecked

    _batchReady = Signal(int, object)  # scan token, {key: row}
    _scanDone = Signal(int, object)  # scan token, [check rows]
    _scanError = Signal(int, str)  # scan token, message
    _rescanResult = Signal(str, int, object, object)  # key, rescan token, row, [check rows]
    _rescanError = Signal(str, int)  # key, rescan token
    _pcResult = Signal(int, object)  # pc token, [check rows]
    _pcError = Signal(int, str)  # pc token, message

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._statuses: dict[str, dict] = {}
        self._scanning = False
        self._scan_token = 0
        # keys rescanned since the running scan started: the scan's older result must not win
        self._fresh: set[str] = set()
        self._rescan_tokens: dict[str, int] = {}
        self._rescans = 0
        self._pc_checks: list[dict] = []
        self._pc_checked = False
        self._pc_token = 0
        self._batchReady.connect(self._on_batch)
        self._scanDone.connect(self._on_scan_done)
        self._scanError.connect(self._on_scan_error)
        self._rescanResult.connect(self._on_rescan_result)
        self._rescanError.connect(self._on_rescan_error)
        self._pcResult.connect(self._on_pc_result)
        self._pcError.connect(self._on_pc_error)

    # --- state ------------------------------------------------------------------

    @Property("QVariantMap", notify=statusesChanged)
    def statuses(self) -> dict:
        """``health.key`` -> ``{state, blocking, likely, headline}``; a game not checked yet is absent."""
        return self._statuses

    @Property(int, notify=statusesChanged)
    def attentionCount(self) -> int:
        return attention_count(self._statuses)

    @Property(bool, notify=scanningChanged)
    def scanning(self) -> bool:
        return self._scanning

    @Property("QVariantList", notify=pcChanged)
    def pcChecks(self) -> list:
        """``{id, state, title, detail, fix}`` per machine check; state ``ok``, ``problem`` or ``unknown``."""
        return self._pc_checks

    @Property(int, notify=pcChanged)
    def pcProblemCount(self) -> int:
        return problem_count(self._pc_checks)

    @Property(bool, notify=pcChanged)
    def pcChecked(self) -> bool:
        """The machine checks have run at least once."""
        return self._pc_checked

    # --- slots --------------------------------------------------------------------

    @Slot("QVariantList")
    def scan(self, games: list) -> None:
        """Check every game in the library; a scan already running stops and its results are dropped."""
        refs = refs_from_rows(games)
        self._scan_token += 1
        token = self._scan_token
        self._fresh = set()
        # games that left the library lose their mark; the others keep theirs until checked again
        keys = {health.key(r) for r in refs}
        if any(k not in keys for k in self._statuses):
            self._statuses = {k: v for k, v in self._statuses.items() if k in keys}
            self.statusesChanged.emit()
        self._set_scanning(True)
        start_worker(self._scan_work, token, refs,
                     on_error=lambda message: self._scanError.emit(token, message))

    @Slot("QVariantMap")
    def rescan(self, game: dict) -> None:
        """Check one game again (after its settings were written)."""
        refs = refs_from_rows([dict(game or {})])
        if not refs:
            return
        ref = refs[0]
        key = health.key(ref)
        self._rescans += 1
        token = self._rescans
        self._rescan_tokens[key] = token
        self._fresh.add(key)
        start_worker(self._rescan_work, key, token, ref,
                     on_error=lambda _message: self._rescanError.emit(key, token))

    @Slot()
    def refreshPc(self) -> None:
        """Run the machine-level checks again."""
        self._pc_token += 1
        token = self._pc_token
        start_worker(self._pc_work, token, on_error=lambda message: self._pcError.emit(token, message))

    # --- workers ------------------------------------------------------------------

    def _scan_work(self, token: int, refs: list[diagnose.GameRef]) -> None:
        machine = diagnose.gather_machine()
        checks = [check_row(c) for c in diagnose.pc_checks(machine)]
        batcher = Batcher(lambda batch: self._batchReady.emit(token, batch))
        health.scan(refs, machine=machine,
                    on_result=lambda key, h: batcher.add(key, health_row(h)),
                    should_stop=lambda: token != self._scan_token)
        batcher.flush()
        self._scanDone.emit(token, checks)

    def _rescan_work(self, key: str, token: int, ref: diagnose.GameRef) -> None:
        machine = diagnose.gather_machine()
        self._rescanResult.emit(key, token, health_row(health.check(ref, machine)),
                                [check_row(c) for c in diagnose.pc_checks(machine)])

    def _pc_work(self, token: int) -> None:
        self._pcResult.emit(token, [check_row(c) for c in diagnose.pc_checks(diagnose.gather_machine())])

    # --- GUI-thread handlers --------------------------------------------------------

    def _on_batch(self, token: int, batch: dict) -> None:
        if token != self._scan_token:
            return  # an older scan
        rows = {k: v for k, v in batch.items() if k not in self._fresh}
        if rows:
            self._statuses = {**self._statuses, **rows}
            self.statusesChanged.emit()

    def _on_scan_done(self, token: int, checks: list) -> None:
        if token != self._scan_token:
            return
        self._set_pc(checks)
        self._set_scanning(False)

    def _on_scan_error(self, token: int, _message: str) -> None:
        if token == self._scan_token:
            self._set_scanning(False)

    def _on_rescan_result(self, key: str, token: int, row: dict, checks: list) -> None:
        if self._rescan_tokens.get(key) != token:
            return  # a newer rescan of this game is on its way
        del self._rescan_tokens[key]
        self._statuses = {**self._statuses, key: row}
        self.statusesChanged.emit()
        self._set_pc(checks)

    def _on_rescan_error(self, key: str, token: int) -> None:
        if self._rescan_tokens.get(key) == token:
            del self._rescan_tokens[key]

    def _on_pc_result(self, token: int, checks: list) -> None:
        if token == self._pc_token:
            self._set_pc(checks)

    def _on_pc_error(self, token: int, _message: str) -> None:
        if token == self._pc_token and not self._pc_checked:
            self._pc_checked = True
            self.pcChanged.emit()

    def _set_pc(self, checks: list) -> None:
        if checks != self._pc_checks or not self._pc_checked:
            self._pc_checks = checks
            self._pc_checked = True
            self.pcChanged.emit()

    def _set_scanning(self, value: bool) -> None:
        if value != self._scanning:
            self._scanning = value
            self.scanningChanged.emit()
