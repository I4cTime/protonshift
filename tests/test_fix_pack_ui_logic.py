"""The plain logic behind the fix pack controller, and its order of work.

The pure helpers are tested as functions. The controller itself is driven
with the worker run inline and the core's ``check``/``status``/``due``/
``reset`` replaced, so nothing here reaches the network, and ``HOME`` points
at a temporary folder, so nothing touches the real home. No event loop: with
the worker inline every signal is delivered directly.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from protonshift.controllers import fix_pack_controller as fpc
from protonshift.controllers.fix_pack_controller import (
    FixPackController,
    checked_label,
    pack_line,
    parse_choice,
    status_map,
)
from protonshift.core import fix_pack_updates as fpu

# --- choice -------------------------------------------------------------------------


def test_choice_from_settings():
    assert parse_choice({"fixPackUpdates": True}) == "on"
    assert parse_choice({"fixPackUpdates": False}) == "off"
    assert parse_choice({}) == "unset"


@pytest.mark.parametrize("value", [1, 0, "true", "false", None, [], {}])
def test_a_value_that_is_not_a_bool_was_never_an_answer(value):
    assert parse_choice({"fixPackUpdates": value}) == "unset"


def test_settings_that_are_not_a_map_count_as_never_asked():
    assert parse_choice([]) == "unset"
    assert parse_choice(None) == "unset"


# --- last check ---------------------------------------------------------------------


def _ts(text: str) -> float:
    return datetime.fromisoformat(text).astimezone().timestamp()


def test_checked_label_on_the_users_clock():
    now = datetime.fromisoformat("2026-12-12T18:00:00").astimezone()
    assert checked_label(_ts("2026-12-12T14:05:00"), now) == "today at 14:05"
    assert checked_label(_ts("2026-12-11T09:30:00"), now) == "yesterday at 09:30"
    assert checked_label(_ts("2026-11-03T21:00:00"), now) == "3 Nov 2026 at 21:00"


def test_checked_label_is_empty_when_never_checked_or_unreadable():
    assert checked_label(None) == ""
    assert checked_label(float("inf")) == ""


# --- the pack in use ----------------------------------------------------------------


def test_pack_line_names_the_kind_revision_and_count():
    assert pack_line("2026.11.5", "bundled", 26, 0) == "Built-in fixes, revision 2026.11.5, 26 fixes."
    assert pack_line("2026.12.1", "downloaded", 1, 0) == "Downloaded fixes, revision 2026.12.1, 1 fix."


def test_pack_line_says_how_many_rules_need_a_newer_app():
    assert pack_line("2026.12.1", "downloaded", 20, 1).endswith(
        " 1 rule needs a newer ProtonShift and is not used.")
    assert pack_line("2026.12.1", "downloaded", 20, 3).endswith(
        " 3 rules need a newer ProtonShift and are not used.")


def test_pack_line_is_empty_before_the_pack_is_known():
    assert pack_line("", "bundled", 0, 0) == ""


def test_status_map_is_plain_values():
    status = fpu.Status("2026.12.1", "downloaded", 26, 2, 1000.0, "updated", "Updated.")
    assert status_map(status) == {
        "revision": "2026.12.1", "origin": "downloaded", "rules": 26, "skipped": 2,
        "last_check": 1000.0, "last_outcome": "updated", "last_message": "Updated.",
    }


# --- the controller -----------------------------------------------------------------


class FakeCore:
    """Stands in for ``fix_pack_updates``: no network, no disk."""

    def __init__(self) -> None:
        self.revision = "2026.11.5"
        self.origin = "bundled"
        self.is_due = True
        self.next_outcome = ("current", "You have the newest fixes.")
        self.last: tuple[float, str, str] | None = None
        self.calls: list[str] = []
        self.automatic: list[bool] = []

    def status(self) -> fpu.Status:
        self.calls.append("status")
        when, outcome, message = self.last or (None, "", "")
        return fpu.Status(self.revision, self.origin, 26, 0, when, outcome, message)

    def due(self, now: float | None = None) -> bool:
        self.calls.append("due")
        return self.is_due

    def check(self, *, automatic: bool = False) -> fpu.CheckResult:
        self.calls.append("check")
        self.automatic.append(automatic)
        outcome, message = self.next_outcome
        if outcome == "updated":
            self.revision, self.origin = "2026.12.1", "downloaded"
        self.last = (1000.0, outcome, message)
        self.is_due = False
        return fpu.CheckResult(outcome, self.revision, message)

    def reset(self) -> bool:
        self.calls.append("reset")
        removed = self.origin == "downloaded"
        self.revision, self.origin = "2026.11.5", "bundled"
        return removed


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "home"
    path.mkdir()
    monkeypatch.setenv("HOME", str(path))
    return path


@pytest.fixture
def core(monkeypatch: pytest.MonkeyPatch, home: Path) -> FakeCore:
    fake = FakeCore()
    for name in ("status", "due", "check", "reset"):
        monkeypatch.setattr(fpc.fix_pack_updates, name, getattr(fake, name))

    def inline(target, *args, on_error=None):
        try:
            target(*args)
        except Exception as exc:  # noqa: BLE001 - mirrors start_worker
            if on_error is not None:
                on_error(f"{type(exc).__name__}: {exc}")

    monkeypatch.setattr(fpc, "start_worker", inline)
    return fake


def _settings(home: Path) -> dict[str, Any]:
    return json.loads((home / ".config" / "protonshift" / "settings.json").read_text(encoding="utf-8"))


def _write_settings(home: Path, data: dict[str, Any]) -> None:
    path = home / ".config" / "protonshift" / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def test_never_asked_means_no_automatic_check(core: FakeCore):
    ctl = FixPackController()
    assert ctl.choice == "unset"
    ctl.refresh()
    ctl.maybeCheck()
    assert "check" not in core.calls
    assert ctl.revision == "2026.11.5" and not ctl.downloaded and ctl.lastChecked == ""


def test_yes_is_stored_beside_the_other_settings_and_checks_when_due(core: FakeCore, home: Path):
    _write_settings(home, {"mode": "dark"})
    ctl = FixPackController()
    ctl.setAutomatic(True)
    assert ctl.choice == "on"
    assert _settings(home) == {"mode": "dark", "fixPackUpdates": True}
    assert core.calls.count("check") == 1 and core.automatic == [True]
    assert ctl.lastOutcome == "current" and ctl.lastMessage == "You have the newest fixes."
    assert not ctl.checking
    # checked a moment ago: not due again
    ctl.maybeCheck()
    assert core.calls.count("check") == 1


def test_no_is_stored_and_never_checks_on_its_own(core: FakeCore, home: Path):
    ctl = FixPackController()
    ctl.setAutomatic(False)
    ctl.maybeCheck()
    assert _settings(home)["fixPackUpdates"] is False
    assert ctl.choice == "off" and "check" not in core.calls
    assert FixPackController().choice == "off"


def test_check_now_ignores_due(core: FakeCore):
    core.is_due = False
    ctl = FixPackController()
    ctl.checkNow()
    assert core.calls.count("check") == 1 and core.automatic == [False]
    assert "due" not in core.calls


def test_a_newer_pack_announces_itself_and_back_to_built_in_too(core: FakeCore):
    ctl = FixPackController()
    changed: list[str] = []
    ctl.packChanged.connect(lambda: changed.append(ctl.revision))
    ctl.refresh()
    assert changed == []  # reading the state is not a change
    core.next_outcome = ("updated", "Updated to revision 2026.12.1 with 26 fixes.")
    ctl.checkNow()
    assert ctl.downloaded and ctl.revision == "2026.12.1"
    assert ctl.lastOutcome == "updated"
    assert changed == ["2026.12.1"]
    ctl.useBuiltIn()
    assert not ctl.downloaded and ctl.lastOutcome == "reset"
    assert changed == ["2026.12.1", "2026.11.5"]


def test_a_check_that_finds_nothing_new_is_not_a_change(core: FakeCore):
    ctl = FixPackController()
    changed: list[bool] = []
    ctl.packChanged.connect(lambda: changed.append(True))
    ctl.refresh()
    ctl.checkNow()
    assert changed == []


def test_a_broken_check_clears_checking_and_says_so(core: FakeCore, monkeypatch: pytest.MonkeyPatch):
    def boom() -> fpu.CheckResult:
        raise RuntimeError("worker died")

    monkeypatch.setattr(fpc.fix_pack_updates, "check", boom)
    ctl = FixPackController()
    ctl.checkNow()
    assert not ctl.checking
    assert ctl.lastOutcome == "failed" and ctl.lastMessage == fpc.CHECK_FAILED
    assert ctl.lastChecked.startswith("today at ")


def test_jobs_run_one_at_a_time(core: FakeCore, monkeypatch: pytest.MonkeyPatch):
    started: list[tuple] = []
    monkeypatch.setattr(fpc, "start_worker", lambda target, *args, on_error=None: started.append((target, args)))
    ctl = FixPackController()
    ctl.refresh()
    ctl.checkNow()
    ctl.checkNow()
    ctl.useBuiltIn()
    assert [args for _t, args in started] == [("refresh",)]  # the rest wait
    assert ctl._pending == ["now", "reset"]
