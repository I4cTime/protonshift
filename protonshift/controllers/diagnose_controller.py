"""QObject bridge for Diagnose: one ranked list of reasons a game may not start or run well.

``run`` takes the library row of a game of any launcher (Steam, a Non-Steam
shortcut, Heroic, Lutris), gathers everything on a worker thread
(``core.diagnose.collect_game``) and keeps the
:class:`~protonshift.core.diagnose.Report` and its findings here; QML only
ever sees plain rows (``to_row``) and maps. A result from an older run
(another game, or a run that was started again) is dropped, so switching
games never shows the previous game's findings. Games are matched by
``health.key`` (``"<source>:<app_id>"``), never by app id alone: a GOG id can
equal a Steam app id.

A fix goes preview first, then apply: ``openPreview`` plans it on the GUI
thread (``fix_apply.plan_for`` is pure), ``apply`` plans it again from the
same report and writes it on a worker, through the Steam or the Heroic
backend by the report's source. Lutris games are never written. The backends
refuse a plan made from settings that changed on disk since, so the user is
never surprised. After a write, ``settingsWritten`` fires (``app.py`` plays
the chime, refreshes the launch options editor for a Steam game or the Heroic
settings card for a Heroic game, and rescans the game's health) and the
diagnosis runs again.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from PySide6.QtCore import Property, QObject, Signal, Slot
from PySide6.QtGui import QGuiApplication

from ..core import diagnose, fix_apply, health
from ..core.snapshots import GameState
from ._worker import start_worker

_SEVERITIES = diagnose.SEVERITY_ORDER
_SHORTCUT_PROTON = "ProtonShift can't apply this to a shortcut from here. Pick a build under Proton version."
LUTRIS_READ_ONLY = "ProtonShift reads Lutris settings but never changes them. Follow the steps in Lutris."
_WRITABLE = ("steam", "heroic")  # the sources a fix can be applied to
# Preview rows shown on one line ("build: before -> after"); the rest are blocks.
_LINE_ROWS = frozenset({"Proton build", "Wine or Proton build"})
_PACK_ORIGINS = ("log", "pack")  # finding origins that come from a fix pack rule


def launcher_name(source: str) -> str:
    """The launcher a player knows the game from: "Steam", "Heroic" or "Lutris"."""
    if source == "heroic":
        return "Heroic"
    if source == "lutris":
        return "Lutris"
    return "Steam"


def _when_label(taken_at: str) -> str:
    """A snapshot's ISO time as the user's local clock reads it ("today at 14:05")."""
    try:
        moment = datetime.fromisoformat(taken_at).astimezone()
    except (TypeError, ValueError):
        return ""
    clock = moment.strftime("%H:%M")
    today = datetime.now().astimezone().date()
    if moment.date() == today:
        return f"today at {clock}"
    if moment.date() == today - timedelta(days=1):
        return f"yesterday at {clock}"
    return f"{moment.day} {moment.strftime('%b %Y')} at {clock}"


def checked_line(report: diagnose.Report) -> str:
    """A quiet line naming what the diagnosis looked at, in the words of the game's launcher."""
    source = report.source
    native = report.native
    if source == "lutris" and not report.settings_readable:
        # A game Diagnose does not cover, or one Lutris no longer lists: only its entry was read.
        return "Checked the game's entry in Lutris. Diagnose only reads; it does not start the game."
    if source == "shortcut":
        parts = ["the shortcut's launch options"]
    elif source == "heroic":
        parts = ["the game's settings in Heroic"]
    elif source == "lutris":
        parts = ["the game's settings in Lutris"]
    else:
        parts = ["the launch options saved in Steam"]
    if not native:
        parts.append({"heroic": "the Wine or Proton build", "lutris": "the Wine build"}.get(source, "the Proton build"))
    if any(f.id == "log-read" for f in report.findings):
        parts.append("the Heroic log" if source == "heroic" else "the Proton log")
    parts.append("the problems ProtonShift knows about")
    parts.append("this PC")
    listed = ", ".join(parts[:-1]) + " and " + parts[-1]
    return f"Checked {listed}. Diagnose only reads; it does not start the game."


def summary_line(report: diagnose.Report) -> str:
    """The report's summary, except that a game whose settings could not be read is never called fine."""
    if not report.settings_readable and report.summary.startswith("No problems found"):
        return "Could not check this game's settings."
    return report.summary


def preview_rows(change: fix_apply.Change) -> list[dict]:
    """``Change.rows`` as maps for QML: ``label``, ``before``, ``after``, ``changed`` and ``line``.

    ``line`` marks a short value (a build name) that reads best on one line;
    the others (launch options, environment, wrappers) are shown as blocks.
    """
    return [
        {"label": label, "before": before, "after": after, "changed": before != after, "line": label in _LINE_ROWS}
        for label, before, after in change.rows
    ]


def pack_tag(finding_origin: str, pack_origin: str, pack_revision: str) -> str:
    """The tag on a finding that came from a downloaded pack's rule ("Downloaded fixes 2026.12.1"); "" otherwise.

    Only rule findings (``log`` and ``pack``) carry it: a built-in check, a
    check of this PC and the user's own fix do not come from the pack.
    """
    if pack_origin != "downloaded" or finding_origin not in _PACK_ORIGINS:
        return ""
    return f"Downloaded fixes {pack_revision}".strip()


def pack_info(report: diagnose.Report | None) -> dict[str, str]:
    """The pack the report's rules came from: ``packRevision`` and ``packOrigin``."""
    if report is None:
        return {"packRevision": "", "packOrigin": "bundled"}
    return {"packRevision": report.pack_revision,
            "packOrigin": "downloaded" if report.pack_origin == "downloaded" else "bundled"}


def finding_rows(report: diagnose.Report) -> list[dict]:
    """The report's findings as rows; a game ProtonShift never writes offers no fix to apply.

    ``packTag`` names the downloaded pack on a finding that came from one of its rules.
    """
    rows = [diagnose.to_row(f, markers=True) for f in report.findings]
    info = pack_info(report)
    for row in rows:
        row["packTag"] = pack_tag(str(row["origin"]), info["packOrigin"], info["packRevision"])
        if report.source == "lutris":
            row["canApply"] = False
    return rows


class DiagnoseController(QObject):
    runningChanged = Signal()
    reportChanged = Signal()  # findings / summary / counts / canApply / launcher / checked
    busyChanged = Signal()
    statusChanged = Signal()
    undoChanged = Signal()  # undoAvailable / undoLabel / undoWhen / undoConflict / undoChangesLaunch
    previewChanged = Signal()

    # A fix or its undo was written (app_id, ok, launch options changed on
    # disk, source). app.py chimes on it, refreshes the launch options editor
    # for a Steam game (its text is reloaded only when the launch options on
    # disk changed, so a Proton-only fix keeps the user's unsaved edits) or
    # the Heroic settings card for a Heroic game, and rescans the game.
    settingsWritten = Signal(str, bool, bool, str)

    _runResult = Signal(int, object, object)  # run token, Report, snapshot | None
    _runError = Signal(int, str)  # run token, message
    _writeResult = Signal(str, str, object, object)  # source, app_id, ApplyResult, snapshot | None
    _writeError = Signal(str, str, str)  # source, app_id, message

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._app_id = ""
        self._source = ""
        self._key = ""
        self._ref: diagnose.GameRef | None = None
        self._run_token = 0
        self._running = False
        self._report: diagnose.Report | None = None
        self._findings: dict[str, diagnose.Finding] = {}
        self._rows: list[dict] = []
        self._summary = ""
        self._checked = ""
        self._error = ""
        self._busy = False
        self._status = ""
        self._status_ok = True
        self._undo = None  # Snapshot | HeroicSnapshot | None
        self._undo_conflict = ""
        self._preview: dict = {}
        self._runResult.connect(self._on_run_result)
        self._runError.connect(self._on_run_error)
        self._writeResult.connect(self._on_write_result)
        self._writeError.connect(self._on_write_error)

    # --- state ------------------------------------------------------------------

    @Property(str, notify=reportChanged)
    def appId(self) -> str:
        return self._app_id

    @Property(str, notify=reportChanged)
    def source(self) -> str:
        """``"steam"``, ``"shortcut"``, ``"heroic"`` or ``"lutris"``; "" before the first run."""
        return self._source

    @Property(str, notify=reportChanged)
    def gameKey(self) -> str:
        """The game's ``health.key``: ``"<source>:<app_id>"``."""
        return self._key

    @Property(str, notify=reportChanged)
    def launcherName(self) -> str:
        return launcher_name(self._source)

    @Property(bool, notify=runningChanged)
    def running(self) -> bool:
        return self._running

    @Property("QVariantList", notify=reportChanged)
    def findings(self) -> list:
        return self._rows

    @Property(str, notify=reportChanged)
    def summary(self) -> str:
        return self._summary

    @Property(str, notify=reportChanged)
    def checked(self) -> str:
        """A quiet line naming what the diagnosis looked at."""
        return self._checked

    @Property(str, notify=reportChanged)
    def error(self) -> str:
        """Why the diagnosis itself failed; "" when it ran."""
        return self._error

    @Property("QVariantMap", notify=reportChanged)
    def counts(self) -> dict:
        """Findings per severity, every severity present (0 when none)."""
        out = dict.fromkeys(_SEVERITIES, 0)
        for row in self._rows:
            out[row["severity"]] = out.get(row["severity"], 0) + 1
        return out

    @Property(bool, notify=reportChanged)
    def hasBlocking(self) -> bool:
        return any(row["severity"] == "blocking" for row in self._rows)

    @Property(bool, notify=reportChanged)
    def canApply(self) -> bool:
        """False for shortcuts, Lutris games and settings that could not be read."""
        report = self._report
        return bool(report and report.can_apply and report.source in _WRITABLE)

    @Property(str, notify=reportChanged)
    def packRevision(self) -> str:
        """The revision of the fix pack the report's rules came from; "" before a report."""
        return pack_info(self._report)["packRevision"]

    @Property(str, notify=reportChanged)
    def packOrigin(self) -> str:
        """``"bundled"`` or ``"downloaded"``: whether that pack came with the app."""
        return pack_info(self._report)["packOrigin"]

    @Property(bool, notify=reportChanged)
    def isShortcut(self) -> bool:
        return self._source == "shortcut"

    @Property(bool, notify=reportChanged)
    def launcherRunning(self) -> bool:
        """The game's launcher is known to be running. False when it is closed and when that is unknown."""
        return bool(self._report and self._report.launcher_running is True)

    @Property(bool, notify=reportChanged)
    def settingsReadable(self) -> bool:
        """The game's own settings were read (True before a report, so nothing is claimed early)."""
        return self._report is None or self._report.settings_readable

    @Property(str, notify=reportChanged)
    def settingsReason(self) -> str:
        """Why the game's settings could not be read; "" when they were."""
        report = self._report
        if report is None or report.settings_readable:
            return ""
        return report.settings_reason or health.COULD_NOT_CHECK

    @Property(str, notify=reportChanged)
    def readOnlyReason(self) -> str:
        """Why no fix can be applied for this launcher at all; "" when fixes can be applied."""
        return LUTRIS_READ_ONLY if self._source == "lutris" else ""

    @Property(bool, notify=busyChanged)
    def busy(self) -> bool:
        """An apply or an undo is being written."""
        return self._busy

    @Property(str, notify=statusChanged)
    def status(self) -> str:
        return self._status

    @Property(bool, notify=statusChanged)
    def statusOk(self) -> bool:
        return self._status_ok

    @Property(bool, notify=undoChanged)
    def undoAvailable(self) -> bool:
        return self._undo is not None

    @Property(str, notify=undoChanged)
    def undoLabel(self) -> str:
        return self._undo.label if self._undo else ""

    @Property(str, notify=undoChanged)
    def undoWhen(self) -> str:
        return _when_label(self._undo.taken_at) if self._undo else ""

    @Property(bool, notify=undoChanged)
    def undoChangesLaunch(self) -> bool:
        """Undo would change Steam's launch options (so it would replace unsaved edits in the editor)."""
        snap = self._undo
        if snap is None or not isinstance(snap.before, GameState) or not isinstance(snap.after, GameState):
            return False
        return snap.before.launch_options != snap.after.launch_options

    @Property(str, notify=undoChanged)
    def undoConflict(self) -> str:
        """Why Undo refused (the settings changed after the fix); "" otherwise."""
        return self._undo_conflict

    @Property("QVariantMap", notify=previewChanged)
    def preview(self) -> dict:
        """The fix being previewed; empty when none is open."""
        return self._preview

    # --- running ------------------------------------------------------------------

    @Slot("QVariantMap", str)
    def run(self, game: dict, protondb_tier: str) -> None:
        """Diagnose one game: ``game`` is its library row as ``library.games`` holds it."""
        ref = diagnose.GameRef.from_row(dict(game or {}), protondb_tier=protondb_tier or "")
        self._start(ref)

    def _start(self, ref: diagnose.GameRef) -> None:
        key = health.key(ref)
        if key != self._key:
            # Another game: nothing from the previous one may stay on screen.
            self._report = None
            self._findings = {}
            self._rows = []
            self._summary = ""
            self._checked = ""
            self._undo = None
            self._undo_conflict = ""
            self._set_status("", True)
            self.undoChanged.emit()
        self._ref = ref
        self._key = key
        self._app_id = ref.app_id
        self._source = ref.source
        self._error = ""
        self._run_token += 1
        token = self._run_token
        self._running = True
        self._clear_preview()
        self.runningChanged.emit()
        self.reportChanged.emit()
        if not ref.app_id:
            self._on_run_error(token, "No game is selected.")
            return
        start_worker(self._run_work, token, ref,
                     on_error=lambda message: self._runError.emit(token, message))

    def _run_work(self, token: int, ref: diagnose.GameRef) -> None:
        report = diagnose.collect_game(ref)
        self._runResult.emit(token, report, _undo_for(ref.source, ref.app_id))

    def _on_run_result(self, token: int, report: diagnose.Report, undo) -> None:
        if token != self._run_token or f"{report.source}:{report.app_id}" != self._key:
            return  # an older run, or a game the user has moved on from
        self._report = report
        self._findings = {f.id: f for f in report.findings}
        self._rows = finding_rows(report)
        self._summary = summary_line(report)
        self._checked = checked_line(report)
        self._error = ""
        self._undo = undo
        self._running = False
        self.reportChanged.emit()
        self.undoChanged.emit()
        self.runningChanged.emit()

    def _on_run_error(self, token: int, message: str) -> None:
        if token != self._run_token:
            return
        self._report = None
        self._findings = {}
        self._rows = []
        self._summary = ""
        self._checked = ""
        self._error = f"Diagnose could not finish: {message}"
        self._running = False
        self.reportChanged.emit()
        self.runningChanged.emit()

    def _rerun(self) -> None:
        if self._ref is not None and self._app_id:
            self._start(self._ref)

    # --- preview ------------------------------------------------------------------

    def _planning_state(self):
        """The settings a plan starts from, or ``(None, reason)`` when there are none to plan on.

        For a shortcut the report's state holds its launch options and its real
        Proton build, so a "use Steam's default" fix is not planned as done.
        """
        if self._report is not None and self._report.state is not None:
            return self._report.state, ""
        launcher = launcher_name(self._source)
        return None, (f"{launcher}'s settings for this game could not be read, so ProtonShift cannot work out "
                      "the change. Follow the steps above by hand.")

    def _plan(self, finding_id: str) -> tuple[diagnose.Finding | None, fix_apply.Change | None, str]:
        finding = self._findings.get(finding_id)
        if finding is None:
            return None, None, ""
        if self._source == "lutris":
            return finding, None, LUTRIS_READ_ONLY
        state, reason = self._planning_state()
        if state is None:
            return finding, None, reason
        return finding, fix_apply.plan_for(finding.actions, state, user=finding.origin == "user"), ""

    @Slot(str)
    def openPreview(self, finding_id: str) -> None:
        """Work out what a fix would change and show it (pure: nothing is written)."""
        finding, change, reason = self._plan(finding_id)
        if finding is None:
            self._clear_preview()
            return
        manual = [a.text for a in finding.actions if a.type == "manual"]
        preview = {
            "findingId": finding.id,
            "title": finding.title,
            "rows": [],
            "launchChanged": False,
            "manual": manual,
            "blocked": reason,
            "note": "",  # a plain sentence for what the user has to do instead
            "changed": False,
            "mode": "none",  # "apply" | "copy" | "none"
        }
        if change is not None:
            launch_changed = proton_changed = False
            if isinstance(change.before, GameState) and isinstance(change.after, GameState):
                launch_changed = change.after.launch_options != change.before.launch_options
                proton_changed = change.after.compat_tool != change.before.compat_tool
            preview.update({
                "rows": preview_rows(change),
                "launchChanged": launch_changed,
                "manual": list(change.manual),
                "blocked": change.blocked,
                "changed": change.changed,
            })
            if not change.blocked and change.changed:
                if self.canApply:
                    preview["mode"] = "apply"
                elif self._source == "shortcut" and launch_changed:
                    preview["mode"] = "copy"
                elif self._source == "shortcut" and proton_changed:
                    # No launch line to copy; the Proton picker sets a shortcut's build.
                    preview["note"] = _SHORTCUT_PROTON
        self._preview = preview
        self.previewChanged.emit()

    @Slot()
    def clearPreview(self) -> None:
        self._clear_preview()

    def _clear_preview(self) -> None:
        if self._preview:
            self._preview = {}
            self.previewChanged.emit()

    @Slot(str, result=bool)
    def copyProposed(self, finding_id: str) -> bool:
        """Copy the launch options a fix would give (for shortcuts, which ProtonShift cannot write)."""
        _finding, change, _reason = self._plan(finding_id)
        clipboard = QGuiApplication.clipboard()
        if change is None or change.blocked or clipboard is None or not isinstance(change.after, GameState):
            self._set_status("There is nothing to copy for this fix.", False)
            return False
        clipboard.setText(change.after.launch_options)
        self._set_status("Copied the new launch options. Paste them into the shortcut's properties in Steam.",
                         True)
        return True

    # --- writing ------------------------------------------------------------------

    @Slot(str)
    def apply(self, finding_id: str) -> None:
        """Write one fix to the game's settings, after saving a snapshot so it can be undone."""
        if self._busy or self._running:
            return
        report = self._report
        finding = self._findings.get(finding_id)
        if (report is None or finding is None or not report.can_apply or report.state is None
                or report.source not in _WRITABLE):
            self._set_status("This fix cannot be applied here.", False)
            return
        self._begin_write()
        source, app_id = report.source, report.app_id
        start_worker(self._apply_work, source, app_id, report.paths, finding, report.state,
                     on_error=lambda message: self._writeError.emit(source, app_id, message))

    def _apply_work(self, source: str, app_id: str, paths, finding, state) -> None:
        change = fix_apply.plan_for(finding.actions, state, user=finding.origin == "user")
        if source == "heroic":
            result = fix_apply.apply_heroic(app_id, change, label=finding.title, finding_id=finding.id)
        else:
            localconfig, config_vdf = paths
            result = fix_apply.apply_change(localconfig, config_vdf, app_id, change,
                                            label=finding.title, finding_id=finding.id)
        self._writeResult.emit(source, app_id, result, _undo_for(source, app_id))

    @Slot(bool)
    def undo(self, force: bool) -> None:
        """Put back the settings from before the latest fix. ``force`` overwrites later changes."""
        if self._busy or self._running:
            return
        report = self._report
        if report is None or self._undo is None or report.source not in _WRITABLE:
            self._set_status("There is no fix to undo for this game.", False)
            return
        self._begin_write()
        source, app_id = report.source, report.app_id
        start_worker(self._undo_work, source, app_id, report.paths, force,
                     on_error=lambda message: self._writeError.emit(source, app_id, message))

    def _undo_work(self, source: str, app_id: str, paths, force: bool) -> None:
        if source == "heroic":
            result = fix_apply.undo_latest_heroic(app_id, force=force)
        else:
            localconfig, config_vdf = paths
            result = fix_apply.undo_latest(localconfig, config_vdf, app_id, force=force)
        self._writeResult.emit(source, app_id, result, _undo_for(source, app_id))

    @Slot()
    def dismissUndoConflict(self) -> None:
        """Keep the settings as they are now; the fix stays undoable."""
        if self._undo_conflict:
            self._undo_conflict = ""
            self.undoChanged.emit()

    def _begin_write(self) -> None:
        self._busy = True
        self._undo_conflict = ""
        self.busyChanged.emit()
        self.undoChanged.emit()

    def _on_write_result(self, source: str, app_id: str, result: fix_apply.ApplyResult, undo) -> None:
        conflict = result.conflict
        current = f"{source}:{app_id}" == self._key
        self._busy = False
        self.busyChanged.emit()
        if current:
            self._undo = undo
            self._undo_conflict = result.message if conflict else ""
            self.undoChanged.emit()
            if not conflict:
                self._set_status(result.message, result.ok)
        self.settingsWritten.emit(app_id, result.ok, result.launch_changed, source)
        # The list has to show the settings as they are now; a plan refused
        # because the settings moved needs a fresh report too.
        if current and not conflict and (result.ok or result.state is not None):
            self._rerun()

    def _on_write_error(self, source: str, app_id: str, message: str) -> None:
        self._busy = False
        self.busyChanged.emit()
        # Whether anything reached the disk is unknown, so the editor keeps
        # unsaved text rather than losing it; its Proton choice is refreshed.
        self.settingsWritten.emit(app_id, False, False, source)
        if f"{source}:{app_id}" == self._key:
            self._set_status(f"Something went wrong, so the change may not be complete: {message}", False)
            self._rerun()

    def _set_status(self, text: str, ok: bool) -> None:
        if text != self._status or ok != self._status_ok:
            self._status = text
            self._status_ok = ok
            self.statusChanged.emit()


def _undo_for(source: str, app_id: str):
    """The fix Undo would take back for this game, or None (shortcuts and Lutris games are never written)."""
    if source == "steam":
        return fix_apply.undo_available(app_id)
    if source == "heroic":
        return fix_apply.undo_available_heroic(app_id)
    return None
