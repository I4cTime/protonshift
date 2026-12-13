"""The contributor and CI command ``python -m protonshift.core.fix_pack_check``."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from protonshift.core import fix_pack, fix_pack_check

BUNDLED = Path(fix_pack.__file__).parent / "data" / "fix_pack.json"


def rule(rule_id: str = "sample-rule", **over: object) -> dict:
    base = {
        "id": rule_id, "title": "Sample", "cause": "Because.", "severity": "blocking",
        "match": {"log": [r"wine: could not load kernel32\.dll"]}, "actions": [],
        "source": "https://github.com/ValveSoftware/Proton/issues/1", "verified": "2026-11-16",
    }
    return {**base, **over}


def write(path: Path, revision: str = "2026.12.1", rules: list | None = None) -> Path:
    data = {"format": fix_pack.PACK_FORMAT, "version": fix_pack.PACK_VERSION, "revision": revision,
            "rules": [rule()] if rules is None else rules}
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_the_bundled_pack_passes(capsys: pytest.CaptureFixture[str]) -> None:
    assert fix_pack_check.main([str(BUNDLED)]) == 0
    pack = fix_pack.load_bundled_pack()
    assert capsys.readouterr().out == f"revision {pack.revision}, {len(pack.rules)} rules\n"


def test_a_rejected_rule_fails_with_a_line_per_problem(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = write(tmp_path / "p.json", rules=[rule(), rule("bad-one", source="https://example.org/x"),
                                              rule("bad-two", severity="loud")])
    assert fix_pack_check.main([str(path)]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    lines = captured.err.strip().splitlines()
    assert len(lines) == 2 and lines[0].startswith("bad-one: ") and lines[1].startswith("bad-two: ")


@pytest.mark.parametrize("content", ["{ broken", json.dumps({"format": "x"})])
def test_a_file_that_does_not_load_fails(tmp_path: Path, content: str, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "p.json"
    path.write_text(content, encoding="utf-8")
    assert fix_pack_check.main([str(path)]) == 1
    assert capsys.readouterr().err


def test_a_missing_pack_or_no_rule_fails(tmp_path: Path) -> None:
    assert fix_pack_check.main([str(tmp_path / "nope.json")]) == 1
    assert fix_pack_check.main([str(write(tmp_path / "p.json", rules=[]))]) == 1


def test_newer_than(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    old = write(tmp_path / "old.json", "2026.12.2")
    assert fix_pack_check.main([str(write(tmp_path / "new.json", "2026.12.10")), "--newer-than", str(old)]) == 0
    # identical bytes are fine
    assert fix_pack_check.main([str(old), "--newer-than", str(old)]) == 0
    same = tmp_path / "copy.json"
    same.write_bytes(old.read_bytes())
    assert fix_pack_check.main([str(same), "--newer-than", str(old)]) == 0
    capsys.readouterr()
    # same revision, other content; and a lower one
    changed = write(tmp_path / "changed.json", "2026.12.2", [rule(), rule("another-rule")])
    assert fix_pack_check.main([str(changed), "--newer-than", str(old)]) == 1
    assert "not higher" in capsys.readouterr().err
    lower = write(tmp_path / "lower.json", "2026.11.9", [rule("another-rule")])
    assert fix_pack_check.main([str(lower), "--newer-than", str(old)]) == 1


def test_newer_than_a_missing_or_unreadable_old_pack_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    new = write(tmp_path / "new.json")
    assert fix_pack_check.main([str(new), "--newer-than", str(tmp_path / "gone.json")]) == 1
    assert "gone.json" in capsys.readouterr().err
    broken = tmp_path / "broken.json"
    broken.write_text("{ nope", encoding="utf-8")
    assert fix_pack_check.main([str(new), "--newer-than", str(broken)]) == 1
    assert "broken.json" in capsys.readouterr().err


def test_wrong_usage_exits_with_two() -> None:
    with pytest.raises(SystemExit) as info:
        fix_pack_check.main([])
    assert info.value.code == 2


def test_it_runs_as_a_module_without_qt() -> None:
    code = ("import sys; "
            "import protonshift.core.fix_pack_check; assert 'PySide6' not in sys.modules")
    done = subprocess.run([sys.executable, "-c", code, str(BUNDLED)], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    run = subprocess.run([sys.executable, "-m", "protonshift.core.fix_pack_check", str(BUNDLED)],
                         capture_output=True, text=True, check=False)
    assert run.returncode == 0 and run.stdout.startswith("revision ")
