"""Downloading, accepting and choosing a fix pack (core/fix_pack_updates.py).

Nothing here reaches the real network or the real home: ``check`` is handed a
fetch function, and the transport is tried against a loopback server.
"""

from __future__ import annotations

import http.server
import json
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from protonshift import __version__
from protonshift.core import fix_pack
from protonshift.core import fix_pack_updates as fpu
from protonshift.core.fix_pack_updates import FetchError

BUNDLED = fix_pack.load_bundled_pack().revision
# Every revision below is built from the bundled one, so raising it never breaks a test.
YEAR = fix_pack.revision_key(BUNDLED)[0]
OLDER = f"{YEAR - 1}.12.30"
NEWER = f"{YEAR + 1}.01.1"


def good_rule(rule_id: str = "sample-rule", **over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": rule_id,
        "title": "Sample problem",
        "cause": "Something is wrong.",
        "severity": "blocking",
        "match": {"log": [r"wine: could not load kernel32\.dll"]},
        "actions": [],
        "source": "https://github.com/ValveSoftware/Proton/issues/1",
        "verified": "2026-11-16",
    }
    base.update(over)
    return base


def pack_dict(*rules: dict[str, Any], revision: str = NEWER, **over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "format": fix_pack.PACK_FORMAT,
        "version": fix_pack.PACK_VERSION,
        "revision": revision,
        "rules": list(rules) if rules else [good_rule()],
    }
    base.update(over)
    return base


def as_bytes(data: Any) -> bytes:
    return json.dumps(data).encode("utf-8")


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "home"
    path.mkdir()
    monkeypatch.setenv("HOME", str(path))
    return path


def run_check(body: bytes | None = None, *, error: str = "", now: float = 1000.0) -> fpu.CheckResult:
    def fake() -> bytes:
        if error:
            raise FetchError(error)
        assert body is not None
        return body

    return fpu.check(fetch=fake, now=now)


def stored(home: Path) -> Path:
    return home / ".config" / "protonshift" / "fix-pack" / "pack.json"


def state_file(home: Path) -> Path:
    return stored(home).with_name("state.json")


# --------------------------------------------------------------------------- #
# check
# --------------------------------------------------------------------------- #

def test_a_newer_pack_is_stored_byte_for_byte(home: Path) -> None:
    body = as_bytes(pack_dict(good_rule("one-rule"), good_rule("two-rule")))
    result = run_check(body)
    assert (result.outcome, result.revision, result.skipped) == ("updated", NEWER, 0)
    assert NEWER in result.message
    assert stored(home).read_bytes() == body
    assert fpu.active_pack().origin == "downloaded"
    assert not list(stored(home).parent.glob(".incoming-*"))


def test_a_bad_rule_among_good_ones_is_skipped_not_fatal(home: Path) -> None:
    bad = good_rule("bad-rule", source="https://example.org/x")
    result = run_check(as_bytes(pack_dict(good_rule(), bad, good_rule("third-rule"))))
    assert result.outcome == "updated" and result.skipped == 1
    active = fpu.active_pack()
    assert [r.id for r in active.pack.rules] == ["sample-rule", "third-rule"]
    assert fpu.status().skipped == 1


@pytest.mark.parametrize("revision", [BUNDLED, OLDER, f"{YEAR - 2}.01.1"])
def test_an_equal_or_older_pack_is_current_not_an_error(home: Path, revision: str) -> None:
    result = run_check(as_bytes(pack_dict(revision=revision)))
    assert result.outcome == "current" and result.revision == BUNDLED
    assert "newest" in result.message
    assert not stored(home).exists()


def test_a_pack_not_higher_than_the_last_download_is_current(home: Path) -> None:
    ten = f"{YEAR + 1}.12.10"
    assert run_check(as_bytes(pack_dict(revision=ten))).outcome == "updated"
    for revision in (ten, f"{YEAR + 1}.12.2"):
        result = run_check(as_bytes(pack_dict(revision=revision)))
        assert result.outcome == "current" and result.revision == ten
    assert json.loads(stored(home).read_text())["revision"] == ten
    assert run_check(as_bytes(pack_dict(revision=f"{YEAR + 2}.01.1"))).outcome == "updated"


@pytest.mark.parametrize(
    "body",
    [
        b"{ not json",
        b"\xff\xfe\x00",
        b"[]",
        b"",
        as_bytes(pack_dict(format="something-else")),
        as_bytes(pack_dict(version=fix_pack.PACK_VERSION + 1)),
        as_bytes(pack_dict(version=fix_pack.PACK_VERSION - 1)),
        as_bytes(pack_dict(revision="soon")),
        as_bytes(pack_dict(extra="key")),
        as_bytes(pack_dict(revision=f"{YEAR + 1}.01.12345")),
        as_bytes(pack_dict(revision=f"{YEAR + 1}.01." + "9" * 5000)),
        b'{"format": "protonshift-fix-pack", "version": 2, "version": 2, "revision": "2099.01.1", "rules": []}',
        as_bytes(pack_dict(good_rule(source="https://example.org/x"))),
        as_bytes(pack_dict()) + b" " * (fix_pack.MAX_PACK_BYTES + 1),
    ],
    ids=["bad-json", "not-utf8", "not-object", "empty", "format", "higher-version", "lower-version",
         "bad-revision", "unknown-key", "five-digit-n", "huge-n", "duplicate-key", "no-rule-loads", "oversize"],
)
def test_a_pack_this_app_cannot_use_is_refused(home: Path, body: bytes) -> None:
    result = run_check(body)
    assert result.outcome == "refused" and result.revision == BUNDLED
    assert not stored(home).exists()
    assert fpu.active_pack().origin == "bundled"
    assert not list(stored(home).parent.glob(".incoming-*"))


def test_a_pack_with_no_rule_is_refused_whatever_its_revision(home: Path) -> None:
    result = run_check(as_bytes(pack_dict(revision=NEWER, rules=[])))
    assert result.outcome == "refused" and not stored(home).exists()


def test_a_failed_fetch_is_a_failed_check(home: Path) -> None:
    result = run_check(error="Couldn't reach the fix server.")
    assert result.outcome == "failed" and result.message == "Couldn't reach the fix server."
    assert result.revision == BUNDLED and not stored(home).exists()


def test_every_outcome_is_recorded(home: Path) -> None:
    run_check(error="offline", now=100.0)
    assert (fpu.status().last_outcome, fpu.status().last_check) == ("failed", 100.0)
    run_check(as_bytes(pack_dict(revision=OLDER)), now=200.0)
    assert (fpu.status().last_outcome, fpu.status().last_check) == ("current", 200.0)
    run_check(b"nope", now=300.0)
    assert fpu.status().last_outcome == "refused"
    run_check(as_bytes(pack_dict()), now=400.0)
    state = fpu.status()
    assert (state.last_outcome, state.last_check, state.origin) == ("updated", 400.0, "downloaded")
    assert state.last_message


def test_an_unwritable_state_does_not_fail_a_good_check(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_a: Any, **_k: Any) -> None:
        raise OSError("read-only")

    monkeypatch.setattr(fpu, "atomic_write_text", refuse)
    result = run_check(as_bytes(pack_dict()))
    assert result.outcome == "updated" and stored(home).is_file()


def test_a_fetch_that_raises_something_else_is_a_failed_check(home: Path) -> None:
    def boom() -> bytes:
        raise RuntimeError("surprise")

    assert fpu.check(fetch=boom, now=1.0).outcome == "failed"


def test_a_revision_with_a_huge_number_is_refused_and_recorded(home: Path) -> None:
    for n in ("12345", "9" * 5000):
        result = run_check(as_bytes(pack_dict(revision=f"{YEAR + 1}.01.{n}")), now=77.0)
        assert result.outcome == "refused" and result.revision == BUNDLED
        assert (fpu.status().last_outcome, fpu.status().last_check) == ("refused", 77.0)
        assert not list(stored(home).parent.glob(".incoming-*"))


def test_check_never_raises_and_always_records_a_state(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a: Any, **_k: Any) -> None:
        raise ValueError("unexpected")

    monkeypatch.setattr(fix_pack, "revision_key", boom)
    result = run_check(as_bytes(pack_dict()), now=55.0)
    assert result.outcome == "failed" and result.message == "The check failed. Try again later."
    assert (fpu.status().last_outcome, fpu.status().last_check) == ("failed", 55.0)
    assert not stored(home).exists() and not list(stored(home).parent.glob(".incoming-*"))


# --------------------------------------------------------------------------- #
# active_pack
# --------------------------------------------------------------------------- #

def put(home: Path, data: bytes) -> None:
    stored(home).parent.mkdir(parents=True, exist_ok=True)
    stored(home).write_bytes(data)


def test_without_a_download_the_bundled_pack_is_used(home: Path) -> None:
    active = fpu.active_pack()
    assert active.origin == "bundled" and active.pack.revision == BUNDLED and active.pack.rules


def test_a_good_download_is_used(home: Path) -> None:
    put(home, as_bytes(pack_dict()))
    active = fpu.active_pack()
    assert active.origin == "downloaded" and [r.id for r in active.pack.rules] == ["sample-rule"]


@pytest.mark.parametrize(
    "data",
    [
        b"{ broken",
        b"",
        as_bytes(pack_dict(revision=OLDER)),
        as_bytes(pack_dict(revision=BUNDLED)),
        as_bytes(pack_dict(rules=[])),
        as_bytes(pack_dict(good_rule(source="https://example.org/x"))),
        as_bytes(pack_dict(extra=1)),
    ],
    ids=["corrupt", "empty", "older-than-bundled", "equal-to-bundled", "no-rules", "no-rule-loads", "unknown-key"],
)
def test_a_download_that_does_not_qualify_means_the_bundled_pack(home: Path, data: bytes) -> None:
    put(home, data)
    assert fpu.active_pack().origin == "bundled"


def test_a_pack_changed_after_storing_is_checked_again(home: Path) -> None:
    run_check(as_bytes(pack_dict()))
    assert fpu.active_pack().origin == "downloaded"
    text = stored(home).read_text()
    stored(home).write_text(text.replace('"protonshift-fix-pack"', '"other"'))
    assert fpu.active_pack().origin == "bundled"
    stored(home).write_text(text.replace("https://github.com/ValveSoftware/Proton/issues/1", "https://evil.example/x"))
    assert fpu.active_pack().origin == "bundled"


def test_a_symlinked_pack_is_not_used(home: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside.json"
    outside.write_bytes(as_bytes(pack_dict()))
    stored(home).parent.mkdir(parents=True)
    stored(home).symlink_to(outside)
    assert fpu.active_pack().origin == "bundled"


def test_a_symlink_inside_the_store_is_not_used(home: Path) -> None:
    real = stored(home).with_name("elsewhere.json")
    put(home, b"")
    stored(home).unlink()
    real.write_bytes(as_bytes(pack_dict()))
    stored(home).symlink_to(real)
    assert fpu.active_pack().origin == "bundled"


def test_a_symlinked_store_directory_to_outside_is_not_used(home: Path, tmp_path: Path) -> None:
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "pack.json").write_bytes(as_bytes(pack_dict()))
    (home / ".config" / "protonshift").mkdir(parents=True)
    (home / ".config" / "protonshift" / "fix-pack").symlink_to(outside)
    # The store itself being a link is the user's own doing; its files still go through the loader.
    assert fpu.active_pack().origin == "downloaded"


def test_a_directory_in_place_of_the_pack_is_ignored(home: Path) -> None:
    stored(home).mkdir(parents=True)
    assert fpu.active_pack().origin == "bundled"


def test_active_pack_never_raises(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a: Any, **_k: Any) -> None:
        raise RuntimeError("x")

    monkeypatch.setattr(fix_pack, "load_pack", boom)
    assert fpu.active_pack().origin == "bundled"


def test_an_unloadable_bundled_pack_gives_way_to_a_download(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    put(home, as_bytes(pack_dict()))
    monkeypatch.setattr(fix_pack, "load_bundled_pack", lambda: fix_pack.Pack("", [], [("pack", "gone")]))
    assert fpu.active_pack().origin == "downloaded"


# --------------------------------------------------------------------------- #
# status, due, reset
# --------------------------------------------------------------------------- #

def write_state(home: Path, text: str) -> None:
    state_file(home).parent.mkdir(parents=True, exist_ok=True)
    state_file(home).write_text(text, encoding="utf-8")


def test_never_checked(home: Path) -> None:
    status = fpu.status()
    assert (status.last_check, status.last_outcome, status.last_message) == (None, "", "")
    assert status.origin == "bundled" and status.revision == BUNDLED and status.rules > 0
    assert fpu.due(now=1000.0)


def test_due_after_a_day_not_before(home: Path) -> None:
    run_check(error="offline", now=10_000.0)
    assert not fpu.due(now=10_000.0 + fpu.CHECK_INTERVAL - 1)
    assert fpu.due(now=10_000.0 + fpu.CHECK_INTERVAL)
    assert not fpu.due(now=10_000.0)


@pytest.mark.parametrize(
    "text",
    ["", "{ broken", "[]", '"x"', "{}", '{"time": "now", "outcome": "ok", "message": "m"}',
     '{"time": true, "outcome": "ok", "message": "m"}', '{"time": 5, "outcome": 3, "message": "m"}',
     '{"time": NaN, "outcome": "ok", "message": "m"}', '{"time": 5, "outcome": "ok"}'],
)
def test_a_corrupt_state_is_never_checked(home: Path, text: str) -> None:
    write_state(home, text)
    status = fpu.status()
    assert status.last_check is None and status.last_outcome == ""
    assert fpu.due(now=1000.0)


def test_a_state_in_the_future_is_never_checked(home: Path) -> None:
    write_state(home, json.dumps({"time": time.time() + 10_000, "outcome": "updated", "message": "m"}))
    assert fpu.status().last_check is None
    assert fpu.due()


def test_a_huge_state_is_ignored(home: Path) -> None:
    write_state(home, json.dumps({"time": 5, "outcome": "ok", "message": "m" * 100_000}))
    assert fpu.status().last_check is None


def test_status_never_raises(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom() -> None:
        raise RuntimeError("x")

    monkeypatch.setattr(fpu, "active_pack", boom)
    assert fpu.status().last_check is None


def test_reset_removes_the_download_and_the_claim(home: Path) -> None:
    run_check(as_bytes(pack_dict()), now=500.0)
    assert fpu.status().origin == "downloaded"
    assert fpu.reset() is True
    assert not stored(home).exists()
    status = fpu.status()
    assert status.origin == "bundled" and status.revision == BUNDLED
    assert status.last_outcome != "updated" and status.last_check == 500.0
    assert fpu.reset() is False


def test_reset_with_nothing_stored(home: Path) -> None:
    assert fpu.reset() is False
    assert fpu.status().last_outcome == ""


def left_of(home: Path) -> Any:
    return json.loads(state_file(home).read_text()).get("left")


def go_back(home: Path, revision: str = NEWER) -> None:
    assert run_check(as_bytes(pack_dict(revision=revision)), now=100.0).outcome == "updated"
    assert fpu.reset() is True
    assert left_of(home) == revision


def test_reset_remembers_the_revision_it_removed(home: Path) -> None:
    go_back(home)
    status = fpu.status()
    assert status.origin == "bundled" and status.last_outcome == "reset" and status.last_check == 100.0


def test_reset_records_left_without_a_readable_state(home: Path) -> None:
    put(home, as_bytes(pack_dict()))
    assert not state_file(home).exists()
    assert fpu.reset() is True
    assert left_of(home) == NEWER
    assert fpu.status().last_outcome == "reset"


def test_an_automatic_check_does_not_take_the_revision_that_was_left(home: Path) -> None:
    go_back(home)
    result = fpu.check(fetch=lambda: as_bytes(pack_dict()), now=200.0, automatic=True)
    assert result.outcome == "current" and result.revision == BUNDLED
    assert NEWER in result.message and "Check now" in result.message and len(result.message) < 200
    assert not stored(home).exists() and fpu.active_pack().origin == "bundled"
    assert left_of(home) == NEWER
    assert fpu.status().last_check == 200.0 and not fpu.due(now=200.0 + 60)


def test_an_automatic_check_takes_a_higher_revision_and_forgets_the_left_one(home: Path) -> None:
    go_back(home)
    higher = f"{YEAR + 1}.01.2"
    result = fpu.check(fetch=lambda: as_bytes(pack_dict(revision=higher)), now=200.0, automatic=True)
    assert result.outcome == "updated" and result.revision == higher
    assert left_of(home) is None


def test_a_manual_check_takes_the_left_revision_again(home: Path) -> None:
    go_back(home)
    result = fpu.check(fetch=lambda: as_bytes(pack_dict()), now=200.0)
    assert result.outcome == "updated" and result.revision == NEWER
    assert fpu.active_pack().origin == "downloaded" and left_of(home) is None


def test_a_failed_check_in_between_keeps_the_left_revision(home: Path) -> None:
    go_back(home)
    assert run_check(error="offline", now=200.0).outcome == "failed"
    assert run_check(b"nope", now=300.0).outcome == "refused"
    assert left_of(home) == NEWER
    assert fpu.check(fetch=lambda: as_bytes(pack_dict()), now=400.0, automatic=True).outcome == "current"


def test_left_survives_an_older_pack_answer(home: Path) -> None:
    go_back(home)
    assert run_check(as_bytes(pack_dict(revision=OLDER)), now=200.0).outcome == "current"
    assert left_of(home) == NEWER


@pytest.mark.parametrize("bad", ["soon", ["2030.01.1"], 5, None, "2026.11.12345", "2026.11." + "9" * 5000, ""])
def test_a_bad_left_value_is_ignored(home: Path, bad: Any) -> None:
    write_state(home, json.dumps({"time": 5, "outcome": "reset", "message": "m", "left": bad}))
    result = fpu.check(fetch=lambda: as_bytes(pack_dict()), now=200.0, automatic=True)
    assert result.outcome == "updated"
    assert fpu.status().last_outcome == "updated"


def test_left_is_read_even_when_the_other_state_fields_are_bad(home: Path) -> None:
    write_state(home, json.dumps({"time": "x", "left": NEWER}))
    assert fpu.status().last_check is None
    assert fpu.check(fetch=lambda: as_bytes(pack_dict()), now=200.0, automatic=True).outcome == "current"


def test_the_store_is_under_the_current_home(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert fpu.store_dir() == home / ".config" / "protonshift" / "fix-pack"
    other = tmp_path / "other"
    monkeypatch.setenv("HOME", str(other))
    assert fpu.store_dir() == other / ".config" / "protonshift" / "fix-pack"


def test_the_published_address_is_fixed() -> None:
    assert fpu.PACK_URL == "https://raw.githubusercontent.com/I4cTime/protonshift/fix-pack/v2/fix_pack.json"
    assert fpu.CHECK_INTERVAL == 86400


# --------------------------------------------------------------------------- #
# the transport, against a loopback server
# --------------------------------------------------------------------------- #

class _Handler(http.server.BaseHTTPRequestHandler):
    seen: list[dict[str, str]] = []

    def log_message(self, *_args: Any) -> None:
        pass

    def do_GET(self) -> None:  # noqa: N802
        type(self).seen.append({k.lower(): v for k, v in self.headers.items()})
        if self.path == "/ok":
            body = b'{"hello": 1}'
            self.send_response(200)
        elif self.path == "/redirect":
            body = b""
            self.send_response(302)
            self.send_header("Location", "/ok")
        elif self.path == "/missing":
            body = b"no"
            self.send_response(404)
        elif self.path == "/accepted":
            body = b"x"
            self.send_response(202)
        elif self.path == "/big":
            body = b"x" * (fix_pack.MAX_PACK_BYTES + 1)
            self.send_response(200)
        elif self.path == "/limit":
            body = b"x" * fix_pack.MAX_PACK_BYTES
            self.send_response(200)
        else:
            body = b""
            self.send_response(500)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def server() -> Iterator[str]:
    _Handler.seen = []
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_address[1]}"
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def test_a_plain_answer_is_returned(server: str) -> None:
    assert fpu._open(f"{server}/ok", 5.0) == b'{"hello": 1}'


def test_a_redirect_is_not_followed(server: str) -> None:
    with pytest.raises(FetchError):
        fpu._open(f"{server}/redirect", 5.0)
    assert len(_Handler.seen) == 1  # /ok was never asked for


@pytest.mark.parametrize("path", ["missing", "accepted", "error"])
def test_any_status_but_200_fails(server: str, path: str) -> None:
    with pytest.raises(FetchError) as info:
        fpu._open(f"{server}/{path}", 5.0)
    assert str(info.value).endswith(".")


def test_a_body_over_the_limit_fails_and_one_at_the_limit_does_not(server: str) -> None:
    with pytest.raises(FetchError, match="2 MB"):
        fpu._open(f"{server}/big", 5.0)
    assert len(fpu._open(f"{server}/limit", 5.0)) == fix_pack.MAX_PACK_BYTES


def test_the_request_names_the_app_and_nothing_else(server: str) -> None:
    fpu._open(f"{server}/ok", 5.0)
    (headers,) = _Handler.seen
    assert headers["user-agent"] == f"ProtonShift/{__version__}"
    for name in ("cookie", "authorization", "referer", "x-forwarded-for", "from"):
        assert name not in headers


def test_a_connection_that_cannot_be_made_fails_in_plain_words() -> None:
    with pytest.raises(FetchError, match="Couldn't reach"):
        fpu._open("http://127.0.0.1:1/ok", 2.0)


def test_fetch_asks_only_for_the_fixed_address(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, float]] = []

    def fake(url: str, timeout: float) -> bytes:
        calls.append((url, timeout))
        return b"body"

    monkeypatch.setattr(fpu, "_open", fake)
    assert fpu.fetch() == b"body" and fpu.fetch(timeout=3.0) == b"body"
    assert calls == [(fpu.PACK_URL, 10.0), (fpu.PACK_URL, 3.0)]
    with pytest.raises(TypeError):
        fpu.fetch(url="https://example.org/")  # type: ignore[call-arg]


def test_a_refusal_message_is_short_and_printable(home: Path) -> None:
    # The loader's reason can quote the downloaded file; Settings shows the message.
    odd_key = "x" * 5000 + "\x1b[31m\n"
    result = run_check(as_bytes(pack_dict(**{odd_key: 1})))
    assert result.outcome == "refused"
    assert len(result.message) <= 300 and result.message.isprintable()
    assert fpu.status().last_message == result.message
