"""The plain logic behind the health and Diagnose controllers (no QObject, no event loop).

Batching of scan results, the counts the Library tab and the System page
show, and the launcher-aware wording of the Diagnose dialog: a Steam game
must read exactly as it did before Heroic and Lutris games joined it.
"""

from __future__ import annotations

from protonshift.controllers.diagnose_controller import (
    LUTRIS_READ_ONLY,
    checked_line,
    finding_rows,
    launcher_name,
    preview_rows,
    summary_line,
)
from protonshift.controllers.health_controller import (
    Batcher,
    attention_count,
    check_row,
    health_row,
    problem_count,
    refs_from_rows,
)
from protonshift.core import diagnose, fix_apply, health
from protonshift.core.fix_pack import Action
from protonshift.core.snapshots import GameState, HeroicState
from protonshift.core.system_checks import Check


def _finding(fid: str = "x", severity: str = "blocking", *, actions=()) -> diagnose.Finding:
    return diagnose.Finding(fid, severity, "Title", "cause", "", "fix", "", "check", tuple(actions))


def _report(source: str, findings=(), *, native: bool = False, readable: bool = True,
            summary: str = "No problems found.") -> diagnose.Report:
    return diagnose.Report(
        app_id="1", findings=list(findings), summary=summary, state=None, can_apply=False,
        steam_running=None, log_path="", paths=(None, None), native=native, source=source,
        settings_readable=readable, settings_reason="" if readable else "Could not read it",
    )


# --- batching ------------------------------------------------------------------------

def test_batcher_hands_on_full_batches_then_the_rest():
    batches: list[dict] = []
    batcher = Batcher(batches.append, size=25)
    for i in range(60):
        batcher.add(f"steam:{i}", {"state": "ok"})
    assert [len(b) for b in batches] == [25, 25]
    batcher.flush()
    assert [len(b) for b in batches] == [25, 25, 10]
    batcher.flush()  # nothing pending: no empty batch
    assert len(batches) == 3


def test_batcher_keeps_the_latest_result_for_a_key():
    batches: list[dict] = []
    batcher = Batcher(batches.append, size=10)
    batcher.add("heroic:a", {"state": "ok"})
    batcher.add("heroic:a", {"state": "look"})
    batcher.flush()
    assert batches == [{"heroic:a": {"state": "look"}}]


# --- counts and rows -------------------------------------------------------------------

def test_attention_counts_wont_start_and_worth_a_look_only():
    statuses = {
        "steam:1": {"state": "attention"},
        "heroic:2": {"state": "look"},
        "lutris:3": {"state": "ok"},
        "lutris:4": {"state": "unknown"},
    }
    assert attention_count(statuses) == 2
    assert attention_count({}) == 0


def test_health_row_is_plain_values():
    row = health_row(health.Health(health.LOOK, 0, 1, "Worth a look: x"))
    assert row == {"state": "look", "blocking": 0, "likely": 1, "headline": "Worth a look: x"}


def test_check_row_and_problem_count():
    rows = [check_row(Check("vulkan", "ok", "Vulkan works", "d", "")),
            check_row(Check("vulkan-32bit", "problem", "No 32-bit driver", "d", "Install it")),
            check_row(Check("odd", "weird-state", "T", "", ""))]
    assert [r["state"] for r in rows] == ["ok", "problem", "unknown"]
    assert rows[1]["fix"] == "Install it"
    assert problem_count(rows) == 1


def test_refs_from_rows_skips_rows_without_an_id():
    refs = refs_from_rows([{"appId": "10", "source": "steam"}, {"appId": ""}, {"source": "heroic"},
                           {"appId": "gog1", "source": "heroic", "store": "gog"}])
    assert [health.key(r) for r in refs] == ["steam:10", "heroic:gog1"]


# --- Diagnose wording ---------------------------------------------------------------------

def test_launcher_names():
    assert [launcher_name(s) for s in ("steam", "shortcut", "heroic", "lutris")] == \
        ["Steam", "Steam", "Heroic", "Lutris"]


def test_checked_line_reads_as_before_for_steam_and_shortcuts():
    log = _finding("log-read", "context")
    assert checked_line(_report("steam", [log])) == (
        "Checked the launch options saved in Steam, the Proton build, the Proton log, "
        "the problems ProtonShift knows about and this PC. Diagnose only reads; it does not start the game.")
    assert checked_line(_report("shortcut", native=True)) == (
        "Checked the shortcut's launch options, the problems ProtonShift knows about and this PC. "
        "Diagnose only reads; it does not start the game.")


def test_checked_line_names_the_launcher():
    heroic_line = checked_line(_report("heroic", [_finding("log-read", "context")]))
    assert "the game's settings in Heroic" in heroic_line and "the Heroic log" in heroic_line
    assert "Steam" not in heroic_line
    assert "the game's settings in Lutris" in checked_line(_report("lutris"))
    assert checked_line(_report("lutris", readable=False)).startswith("Checked the game's entry in Lutris.")


def test_unreadable_settings_are_never_called_fine():
    assert summary_line(_report("lutris", readable=False)) == "Could not check this game's settings."
    assert summary_line(_report("steam", summary="1 problem")) == "1 problem"
    assert summary_line(_report("steam")) == "No problems found."


def test_lutris_findings_never_offer_a_fix():
    fixable = _finding(actions=[Action("env", key="DXVK_HUD", value="1")])
    assert finding_rows(_report("steam", [fixable]))[0]["canApply"] is True
    assert finding_rows(_report("lutris", [fixable]))[0]["canApply"] is False
    assert LUTRIS_READ_ONLY.startswith("ProtonShift reads Lutris settings but never changes them.")


def test_preview_rows_for_both_backends():
    steam = fix_apply.Change(GameState("a %command%", "proton_9_0"), GameState("b %command%", "proton_9_0"), (), "")
    rows = preview_rows(steam)
    assert [(r["label"], r["changed"], r["line"]) for r in rows] == [
        ("Launch options", True, False), ("Proton build", False, True)]
    heroic = fix_apply.Change(HeroicState((), (("gamemoderun", ""),), "", None),
                              HeroicState((), (), "", None), (), "")
    rows = preview_rows(heroic)
    assert rows[0] == {"label": "Wrappers", "before": "gamemoderun", "after": "", "changed": True, "line": False}
    assert rows[-1]["label"] == "Wine or Proton build" and rows[-1]["line"] is True
