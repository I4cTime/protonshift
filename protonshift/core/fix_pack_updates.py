"""Download a newer fix pack and decide which pack Diagnose uses.

``docs/fix-pack.md`` ("Distribution") is the contract. The app never asks on
its own account: callers decide whether the user allowed a check. A download
is a plain request to one fixed address, carries only the app's name and
version, and is never trusted more than the bundled pack: it goes through the
same loader (``fix_pack.load_pack``) and is used only when it is a pack this
app understands, has a higher revision than the one in use, and at least one
rule loads. The accepted bytes are kept as ``pack.json`` and are read through
the loader again on every use, so a changed copy is checked like a download.

Pure Python, stdlib only - exercised in tests/test_fix_pack_updates.py and
tests/test_core_safety.py.
"""

from __future__ import annotations

import contextlib
import http.client
import json
import math
import os
import ssl
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .. import __version__
from . import fix_pack
from .fsutil import atomic_write_text
from .paths import PathValidationError, validate_within

PACK_URL = f"https://raw.githubusercontent.com/I4cTime/protonshift/fix-pack/v{fix_pack.PACK_VERSION}/fix_pack.json"
CHECK_INTERVAL = 24 * 3600

_PACK_FILE = "pack.json"
_STATE_FILE = "state.json"
_USER_AGENT = f"ProtonShift/{__version__}"
_MAX_STATE_BYTES = 16 * 1024
_MAX_MESSAGE = 300


class FetchError(RuntimeError):
    """The download failed. The message is a plain sentence for the user."""


def store_dir() -> Path:
    """Where the downloaded pack and the check state live, resolved per call."""
    return Path.home() / ".config" / "protonshift" / "fix-pack"


# --------------------------------------------------------------------------- #
# transport
# --------------------------------------------------------------------------- #

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is a failed check: the answer comes from this address or not at all."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def _open(url: str, timeout: float) -> bytes:
    """GET ``url`` and return the body. Raises :class:`FetchError`.

    No redirect is followed, only a 200 counts, and at most
    ``MAX_PACK_BYTES + 1`` bytes are read. Certificates are checked by the
    default context. No cookie handler is installed.
    """
    opener = urllib.request.build_opener(_NoRedirect)
    request = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    try:
        with opener.open(request, timeout=timeout) as response:
            if response.status != 200:
                raise FetchError(f"The fix server answered with status {response.status}.")
            body: bytes = response.read(fix_pack.MAX_PACK_BYTES + 1)
    except FetchError:
        raise
    except urllib.error.HTTPError as exc:
        if 300 <= exc.code < 400:
            raise FetchError("The fix server tried to send us somewhere else, so the check was stopped.") from None
        raise FetchError(f"The fix server answered with an error ({exc.code}).") from None
    except (ssl.SSLError, ssl.CertificateError):
        raise FetchError("The connection to the fix server could not be made secure.") from None
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, ssl.SSLError):
            raise FetchError("The connection to the fix server could not be made secure.") from None
        if isinstance(exc.reason, TimeoutError):
            raise FetchError("The fix server took too long to answer.") from None
        raise FetchError("Couldn't reach the fix server. Check your connection and try again.") from None
    except TimeoutError:
        raise FetchError("The fix server took too long to answer.") from None
    except (OSError, http.client.HTTPException, ValueError):
        raise FetchError("Couldn't reach the fix server. Check your connection and try again.") from None
    if len(body) > fix_pack.MAX_PACK_BYTES:
        raise FetchError("The fix file is larger than the 2 MB limit, so it was not used.")
    return body


def fetch(*, timeout: float = 10.0) -> bytes:
    """Download the published pack from :data:`PACK_URL`. Raises :class:`FetchError`."""
    return _open(PACK_URL, timeout)


# --------------------------------------------------------------------------- #
# which pack is in use
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class ActivePack:
    pack: fix_pack.Pack
    origin: str  # "bundled" | "downloaded"


def _key(revision: str) -> tuple[int, int, int]:
    try:
        return fix_pack.revision_key(revision)
    except fix_pack.PackError:
        return (0, 0, 0)


def _stored_pack(bundled: fix_pack.Pack) -> fix_pack.Pack | None:
    """The downloaded pack when it loads, holds a rule and beats ``bundled``; else None."""
    base = store_dir()
    path = base / _PACK_FILE
    try:
        if path.is_symlink() or not path.is_file():
            return None
        validate_within(base, path)
        pack = fix_pack.load_pack(path)
        if not pack.rules or fix_pack.revision_key(pack.revision) <= _key(bundled.revision):
            return None
    except (OSError, PathValidationError, fix_pack.PackError, RuntimeError):
        return None
    return pack


def active_pack() -> ActivePack:
    """The pack Diagnose uses. Never raises; anything doubtful means the bundled pack."""
    bundled = fix_pack.load_bundled_pack()
    try:
        stored = _stored_pack(bundled)
    except Exception:  # noqa: BLE001 - the bundled pack is always a safe answer
        stored = None
    if stored is not None:
        return ActivePack(stored, "downloaded")
    return ActivePack(bundled, "bundled")


# --------------------------------------------------------------------------- #
# state
# --------------------------------------------------------------------------- #

def _read_raw_state() -> dict[str, Any]:
    """The state file as a dict, size-capped; ``{}`` when missing or unreadable."""
    path = store_dir() / _STATE_FILE
    try:
        if path.is_symlink():
            return {}
        with open(path, "rb") as fh:
            raw = fh.read(_MAX_STATE_BYTES + 1)
        if len(raw) > _MAX_STATE_BYTES:
            return {}
        data = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def _left_revision() -> str:
    """The revision the user went back from, or "" (it needs no other state field)."""
    left = _read_raw_state().get("left")
    try:
        fix_pack.revision_key(left)  # type: ignore[arg-type]
    except Exception:  # noqa: BLE001 - a bad value is no value, and the state must still be written
        return ""
    return str(left)


def _read_state(now: float | None = None) -> dict[str, Any]:
    """The last attempt as ``{"time", "outcome", "message"}``; ``{}`` when unknown."""
    data = _read_raw_state()
    when = data.get("time")
    outcome = data.get("outcome")
    message = data.get("message")
    if (
        type(when) not in (int, float)
        or math.isnan(when)
        or not isinstance(outcome, str)
        or not isinstance(message, str)
    ):
        return {}
    current = time.time() if now is None else now
    if when > current:
        return {}
    return {"time": float(when), "outcome": outcome[:40], "message": message[:_MAX_MESSAGE]}


def _write_state(when: float, outcome: str, message: str, *, left: str | None = None) -> None:
    """Best effort: a state file that cannot be written never fails a check.

    The revision the user left is carried forward unless ``left`` is given
    ("" clears it).
    """
    with contextlib.suppress(OSError, ValueError):
        base = store_dir()
        base.mkdir(parents=True, exist_ok=True)
        payload: dict[str, Any] = {"time": when, "outcome": outcome, "message": message}
        kept = _left_revision() if left is None else left
        if kept:
            payload["left"] = kept
        atomic_write_text(base / _STATE_FILE, json.dumps(payload, indent=2) + "\n")


@dataclass(frozen=True)
class CheckResult:
    outcome: str  # "updated" | "current" | "refused" | "failed"
    revision: str  # revision in use after the check
    message: str  # one plain sentence for Settings
    skipped: int = 0  # rules of the accepted pack this app dropped


def _finish(when: float, outcome: str, message: str, *, skipped: int = 0, left: str | None = None) -> CheckResult:
    # A refusal quotes the loader, which can quote the downloaded file: keep it short and printable.
    message = "".join(ch if ch.isprintable() else " " for ch in message)[:_MAX_MESSAGE]
    revision = active_pack().pack.revision
    _write_state(when, outcome, message, left=left)
    return CheckResult(outcome, revision, message, skipped)


def _incoming(body: bytes) -> tuple[fix_pack.Pack, Path]:
    """Write ``body`` next to its destination and load it through the loader."""
    base = store_dir()
    base.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".incoming-", suffix=".json", dir=base)
    tmp = Path(name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(body)
        return fix_pack.load_pack(tmp), tmp
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def check(
    *, fetch: Callable[[], bytes] = fetch, now: float | None = None, automatic: bool = False
) -> CheckResult:
    """Look for a newer pack and keep it when the contract allows. Never raises.

    An ``automatic`` check does not take the revision the user went back from
    (see :func:`reset`), only a higher one; "Check now" takes any revision
    higher than the pack in use.
    """
    when = time.time() if now is None else now
    try:
        return _check(fetch, when, automatic)
    except Exception:  # noqa: BLE001 - the promise is a recorded state, whatever went wrong
        return _finish(when, "failed", "The check failed. Try again later.")


def _check(fetch: Callable[[], bytes], when: float, automatic: bool) -> CheckResult:
    try:
        body = fetch()
    except FetchError as exc:
        return _finish(when, "failed", str(exc) or "The check failed.")
    except Exception:  # noqa: BLE001 - a broken transport is a failed check
        return _finish(when, "failed", "The check failed. Try again later.")

    if not isinstance(body, bytes | bytearray) or len(body) > fix_pack.MAX_PACK_BYTES:
        return _finish(when, "refused", "The downloaded fixes were too large and were not used.")
    body = bytes(body)
    try:
        pack, tmp = _incoming(body)
    except fix_pack.PackError as exc:
        return _finish(when, "refused", f"The downloaded fixes were not used: {exc}.")
    except OSError:
        return _finish(when, "failed", "Couldn't save the downloaded fixes.")

    try:
        in_use = active_pack().pack
        incoming = fix_pack.revision_key(pack.revision)
        if incoming <= _key(in_use.revision):
            return _finish(when, "current", "You have the newest fixes.")
        left = _left_revision()
        if automatic and left and incoming <= _key(left):
            return _finish(
                when,
                "current",
                f'Revision {pack.revision} is not used because you went back to the built-in fixes. '
                '"Check now" takes it again.',
            )
        if not pack.rules:
            return _finish(when, "refused", "The downloaded fixes held no usable rule and were not used.")
        try:
            os.replace(tmp, store_dir() / _PACK_FILE)
        except OSError:
            return _finish(when, "failed", "Couldn't save the downloaded fixes.")
        skipped = len(pack.rejected)
        message = f"Updated to revision {pack.revision} with {len(pack.rules)} fixes."
        if skipped:
            noun = "rule needs" if skipped == 1 else "rules need"
            message += f" {skipped} {noun} a newer ProtonShift and was skipped."
        return _finish(when, "updated", message, skipped=skipped, left="")
    finally:
        tmp.unlink(missing_ok=True)


# --------------------------------------------------------------------------- #
# status for Settings
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class Status:
    revision: str
    origin: str
    rules: int
    skipped: int
    last_check: float | None  # time of the last attempt, any outcome
    last_outcome: str  # "" when never checked
    last_message: str


def status() -> Status:
    """What is in use and when it was last checked. Never raises."""
    try:
        active = active_pack()
        state = _read_state()
        return Status(
            revision=active.pack.revision,
            origin=active.origin,
            rules=len(active.pack.rules),
            skipped=len(active.pack.rejected),
            last_check=state.get("time"),
            last_outcome=state.get("outcome", ""),
            last_message=state.get("message", ""),
        )
    except Exception:  # noqa: BLE001
        return Status("", "bundled", 0, 0, None, "", "")


def due(now: float | None = None) -> bool:
    """True when no attempt was made in the last :data:`CHECK_INTERVAL`."""
    current = time.time() if now is None else now
    state = _read_state(current)
    last = state.get("time")
    return last is None or current - last >= CHECK_INTERVAL


def reset() -> bool:
    """Delete the downloaded pack and remember its revision. True when one was removed.

    The revision is kept as ``left`` so the daily check does not bring the
    same pack straight back.
    """
    path = store_dir() / _PACK_FILE
    removed = False
    left = ""
    try:
        if path.is_symlink() or path.exists():
            with contextlib.suppress(Exception):
                kept = _stored_pack(fix_pack.load_bundled_pack())
                left = kept.revision if kept is not None else ""
            path.unlink()
            removed = True
    except OSError:
        return False
    if removed:
        state = _read_state()
        _write_state(state.get("time", time.time()), "reset", "Back to the built-in fixes.", left=left or None)
    return removed
