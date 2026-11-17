"""Where Heroic writes a game's launch log, and whether Heroic is running."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from protonshift.core import heroic, heroic_log
from protonshift.core.heroic import HeroicGame


def _game(store: str, app_id: str = "1234") -> HeroicGame:
    return HeroicGame(app_id=app_id, name="G", store=store, install_path=None, prefix_path=None)


@pytest.fixture(autouse=True)
def _not_sandboxed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(heroic_log, "in_flatpak", lambda: False)


@pytest.mark.parametrize(("store", "runner"), [
    ("gog", "gog"), ("epic", "legendary"), ("amazon", "nile"), ("sideload", "sideload"),
])
def test_native_log_path_per_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, store: str, runner: str) -> None:
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    root = tmp_path / ".config" / "heroic"
    assert heroic_log.log_path(_game(store), root) == (
        tmp_path / ".local" / "state" / "Heroic" / "logs" / "games" / f"1234_{runner}" / "launch.log"
    )


def test_native_log_path_follows_xdg_state_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    path = heroic_log.log_path(_game("gog"), tmp_path / ".config" / "heroic")
    assert path == tmp_path / "state" / "Heroic" / "logs" / "games" / "1234_gog" / "launch.log"


def test_relative_xdg_state_home_is_ignored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", "relative/state")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    path = heroic_log.log_path(_game("gog"), tmp_path / ".config" / "heroic")
    assert path is not None and path.is_relative_to(tmp_path / ".local" / "state")


def test_our_own_sandbox_state_home_is_ignored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(heroic_log, "in_flatpak", lambda: True)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "ours"))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    path = heroic_log.log_path(_game("gog"), tmp_path / ".config" / "heroic")
    assert path is not None and path.is_relative_to(tmp_path / ".local" / "state")


def test_flatpak_log_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "ignored"))
    app = tmp_path / ".var" / "app" / heroic.HEROIC_FLATPAK_ID
    path = heroic_log.log_path(_game("epic", "Fortnite"), app / "config" / "heroic")
    assert path == app / ".local" / "state" / "Heroic" / "logs" / "games" / "Fortnite_legendary" / "launch.log"


def test_log_path_uses_the_resolved_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = tmp_path / ".var" / "app" / heroic.HEROIC_FLATPAK_ID
    root = app / "config" / "heroic"
    root.mkdir(parents=True)
    monkeypatch.setattr(heroic, "HEROIC_ROOTS", [tmp_path / "absent", root])
    path = heroic_log.log_path(_game("gog"))
    assert path is not None and path.is_relative_to(app)


def test_no_log_path_without_heroic(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(heroic, "HEROIC_ROOTS", [tmp_path / "absent"])
    assert heroic_log.log_path(_game("gog")) is None


@pytest.mark.parametrize("app_id", ["", "..", ".hidden", "a/b", "../../x", "a\x00b"])
def test_no_log_path_for_an_id_that_is_no_folder_name(tmp_path: Path, app_id: str) -> None:
    assert heroic_log.log_path(_game("gog", app_id), tmp_path) is None


def test_no_log_path_for_an_unknown_store(tmp_path: Path) -> None:
    assert heroic_log.log_path(_game("zoom"), tmp_path) is None


# --- heroic_running ----------------------------------------------------------------


class _Runner:
    def __init__(self, code: int) -> None:
        self.code = code
        self.calls: list[tuple[list[str], dict]] = []

    def __call__(self, argv: list[str], **kwargs: object) -> subprocess.CompletedProcess:
        self.calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, self.code, "", "")


def _raising(exc: BaseException):
    def run(*_a: object, **_k: object) -> subprocess.CompletedProcess:
        raise exc
    return run


def test_heroic_running_states() -> None:
    run = _Runner(0)
    assert heroic_log.heroic_running(run) is True
    argv, kwargs = run.calls[0]
    assert argv == ["pgrep", "-x", "heroic"]
    assert kwargs["timeout"] == 5
    assert heroic_log.heroic_running(_Runner(1)) is False
    assert heroic_log.heroic_running(_Runner(2)) is None
    assert heroic_log.heroic_running(_raising(FileNotFoundError())) is None
    assert heroic_log.heroic_running(_raising(subprocess.TimeoutExpired(["pgrep"], 5))) is None
