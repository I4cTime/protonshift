"""Diagnose: one ranked list of the reasons a game may not start or run well.

Four sources feed it, in this order: the launch check (the game's own
settings), the Proton log, the fix pack's rules (and the user's own fixes),
and the system checks (the machine under every game). Each becomes a
:class:`Finding` with a severity from :data:`SEVERITY_ORDER`, evidence where
there is some, and the actions of a one-click fix where one is known.

Everything down to :func:`to_row` is pure and works on a :class:`Facts`, so
tests never need Steam or a display. The disk is read below that, in two
steps: :func:`gather_machine` reads what every game shares once (Steam's two
config files for all games, the GPU, the Vulkan checks, which launchers are
running), and :func:`collect_game` diagnoses one :class:`GameRef` on top of
it, from any launcher: a Steam game, a Non-Steam shortcut, a Heroic game or a
Lutris game. :func:`collect` is the older Steam-only entry point and
delegates. All of them read only, and never start a game.

After ``gather_machine``, checking one game starts no process and parses no
Steam VDF file, so ``core/health.py`` can check a whole library cheaply.

Diagnose prefers a missed finding to a false one: a fact that could not be
found out never satisfies a rule's condition (``docs/fix-pack.md``).
"""

from __future__ import annotations

import os
import re
import shlex
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

from . import (
    compat_tool,
    fix_apply,
    fix_pack,
    gpu,
    heroic,
    heroic_check,
    heroic_config,
    heroic_log,
    host,
    launch_check,
    lutris,
    lutris_check,
    lutris_config,
    proton_log,
    snapshots,
    steam,
    system_checks,
    tool_check,
    vdf_config,
)
from .compat_tool import is_steam_runtime
from .display import _is_wayland
from .fix_pack import Action, Rule, When, match_log
from .gpu import GPUInfo
from .launch_merge import KNOWN_COMMANDS, prefix_commands, prefix_env, split_line
from .lutris import LutrisGame
from .snapshots import GameState, HeroicState
from .system_checks import Check

SEVERITY_ORDER = ("blocking", "likely", "advice", "context", "ok")

_LEVELS = {"error": "blocking", "warn": "likely", "info": "context", "ok": "ok"}
# Launch check findings about Proton itself, which a native game does not use.
_PROTON_ONLY_IDS = ("proton-", "prefix-", "anticheat-")
_LAUNCH_ACTIONS = frozenset({"env", "unset_env", "game_arg", "remove_word", "single_command", "add_command",
                             "user_snippet"})
_MAX_EVIDENCE = 300

T = TypeVar("T")


@dataclass(frozen=True)
class Facts:
    app_id: str
    steam_app: bool  # False for a Non-Steam shortcut (and for any game of another launcher)
    native: bool  # a native Linux game: no Proton involved
    launch_options: str  # Steam only; "" for other launchers
    launch_options_readable: bool  # Steam: the launch options; Heroic: its settings file
    compat_tool: str  # "" = Steam's default; Heroic: the name of the build the game runs with
    proton_family: str  # "valve" | "ge" | "cachyos" | "other" | "" (unknown)
    proton_major: int | None
    gpu_vendors: frozenset[str]  # subset of {"nvidia","amd","intel"}; empty = unknown
    session: str  # "wayland" | "x11" | "" (unknown)
    log_lines: tuple[str, ...] | None  # None = no log file
    log_modified: str  # "" when no log
    log_path: str = ""  # the log file as the user knows the path; "" when none
    # The launcher whose rules apply: "steam" (Non-Steam shortcuts too), "heroic" or "lutris".
    launcher: str = "steam"
    # "proton" | "wine" | "" (unknown). For Steam it is worked out (see _runner); set for Heroic.
    runner: str = ""
    # Heroic: the wrapper programs as written, and the environment list.
    wrappers: tuple[str, ...] = ()
    env: tuple[tuple[str, str], ...] = ()
    # Heroic: whether its verbose logs setting is on; None for Steam (read off the launch options).
    log_enabled: bool | None = None
    # Heroic: the log is there but could not be read (often ProtonShift's own Flatpak).
    log_unreadable: bool = False


@dataclass(frozen=True)
class Finding:
    id: str
    severity: str  # one of SEVERITY_ORDER
    title: str
    cause: str
    evidence: str  # the log line or the setting that triggered it; "" when none
    fix: str  # prose: what to do
    source: str  # URL, "" when none
    origin: str  # "check" | "log" | "system" | "pack" | "user"
    actions: tuple[Action, ...]
    # About this computer, not the game (the Vulkan checks). A health scan of
    # the library does not count these against each game.
    about_pc: bool = False
    # Rests on the game's log, so it may be out of date once a fix was applied.
    from_log: bool = False


# --------------------------------------------------------------------------- #
# facts
# --------------------------------------------------------------------------- #

# Steam's own names carry no minor part. ``proton_9_0`` and the like are not
# Valve names: older ProtonShift builds wrote them, and Steam does not know them.
_VALVE_RE = re.compile(r"proton_([0-9]+)")
_VALVE_NAMED = frozenset({"proton_experimental", "proton_hotfix"})
_GE_RE = re.compile(r"GE-Proton([0-9]+)-[0-9]+")
_GE_OLD_RE = re.compile(r"Proton-([0-9]+)\.[0-9]+-GE-[0-9]+(?:-[A-Za-z]+)?")
# Distro packages register GE without a version in the name (Arch's
# proton-ge-custom-bin calls itself "Proton-GE").
_GE_UNVERSIONED = frozenset({"proton-ge", "proton-ge-custom", "ge-proton"})
_CACHYOS_VERSION_RE = re.compile(r"cachyos[-_]v?([0-9]+)\.[0-9]+")


def _valve_major(digits: str) -> int | None:
    if digits.startswith("0"):
        return None
    if len(digits) == 1:
        return int(digits)
    # Up to 6.3 Valve ran major and minor together (proton_513 is 5.13,
    # proton_63 is 6.3); from 7 on the name is the major alone (proton_10).
    if digits[0] in "3456":
        return int(digits[0])
    if len(digits) == 2 and digits[0] in "12":
        return int(digits)
    return None


def heroic_proton_facts(build_name: str) -> tuple[str, int | None]:
    """``(family, major)`` of a Proton build Heroic names; unknown when the name does not tell.

    Heroic shows a Proton build found in Steam's folders as ``Proton - <name>``,
    so that part is dropped before :func:`proton_build` reads the name. Heroic's
    names are display names, not Steam's internal ones, so "other" (a name
    :func:`proton_build` does not know) is read as unknown, never as a family.
    """
    name = (build_name or "").strip()
    if name.startswith("Proton - "):
        name = name[len("Proton - "):].strip()
    family, major = proton_build(name)
    if family in ("", "other"):
        return "", None
    return family, major


def steam_provides(tool_name: str) -> bool:
    """True for a tool Steam itself downloads when a game needs it: Valve's Proton or a Steam runtime."""
    return proton_build(tool_name)[0] == "valve" or is_steam_runtime(tool_name)


def proton_facts(tool_name: str, native: bool) -> tuple[str, int | None]:
    """``(family, major)`` for :class:`Facts`: unknown for a native game or a Steam runtime.

    Neither runs the game through Proton, so no ``proton_*`` rule condition
    may hold for them, ``proton_family: ["other"]`` included.
    """
    if native or is_steam_runtime(tool_name):
        return "", None
    return proton_build(tool_name)


# How deep guess_native looks for a Windows program, and how many entries it
# reads at most, so the guess stays quick on a 100 GB install.
_NATIVE_SCAN_DEPTH = 3  # the install folder and two levels of folders below it
_NATIVE_SCAN_ENTRIES = 20000


def guess_native(compat_tool: str | None, prefix_path: Path | None, install_path: Path | None) -> bool:
    """A conservative guess that a Steam game is a native Linux game.

    True only when all hold: no compatibility tool is forced for it
    (``compat_tool`` is ``""``) or the forced one is a Steam runtime, its
    compatdata prefix folder does not exist, and its install folder holds no
    ``.exe`` file within two folder levels. Anything that could not be found
    out (``compat_tool`` None, a path unknown or unreadable, too many entries)
    gives False. The guess errs toward "Proton" on purpose: a native game
    hides the Proton checks, the log and the prefix, so a wrong "native" would
    hide the very findings a Windows game needs.
    """
    if compat_tool is None or (compat_tool and not is_steam_runtime(compat_tool)):
        return False
    if prefix_path is None or install_path is None:
        return False
    try:
        if prefix_path.exists() or not install_path.is_dir():
            return False
    except OSError:
        return False
    pending: list[tuple[Path, int]] = [(install_path, 0)]
    seen = 0
    while pending:
        folder, depth = pending.pop()
        try:
            entries = list(folder.iterdir())
        except OSError:
            return False
        seen += len(entries)
        if seen > _NATIVE_SCAN_ENTRIES:
            return False
        for entry in entries:
            if entry.name.lower().endswith(".exe"):
                return False
            try:
                if depth + 1 < _NATIVE_SCAN_DEPTH and entry.is_dir() and not entry.is_symlink():
                    pending.append((entry, depth + 1))
            except OSError:
                return False
    return True


def proton_build(tool_name: str) -> tuple[str, int | None]:
    """``(family, major)`` of a compatibility tool's internal name.

    The version is only ever read off the name; a name that does not carry one
    in a known shape gives ``None``, never a guess.
    """
    name = (tool_name or "").strip()
    if not name:
        return "", None
    if name in _VALVE_NAMED:
        return "valve", None
    m = _VALVE_RE.fullmatch(name)
    if m:
        return "valve", _valve_major(m.group(1))
    m = _GE_RE.fullmatch(name) or _GE_OLD_RE.fullmatch(name)
    if m:
        return "ge", int(m.group(1))
    lower = name.lower()
    if lower in _GE_UNVERSIONED:
        return "ge", None
    if "cachyos" in lower:
        m = _CACHYOS_VERSION_RE.search(lower)
        return "cachyos", int(m.group(1)) if m else None
    return "other", None


# Kernel driver names (what gpu.py reports from sysfs) and words in the
# product names nvidia-smi reports.
_DRIVER_VENDORS = {
    "amdgpu": "amd", "radeon": "amd",
    "i915": "intel", "xe": "intel",
    "nvidia": "nvidia", "nouveau": "nvidia",
}
_NAME_WORDS = {
    "nvidia": "nvidia", "geforce": "nvidia", "quadro": "nvidia",
    "amd": "amd", "radeon": "amd",
    "intel": "intel",
}


def gpu_vendors(gpus: Iterable[GPUInfo]) -> frozenset[str]:
    """The vendors of ``gpus``; a name or driver that says nothing adds nothing."""
    found: set[str] = set()
    for info in gpus:
        for text in (getattr(info, "name", ""), getattr(info, "driver", "")):
            if not isinstance(text, str):
                continue
            lower = text.strip().lower()
            if lower in _DRIVER_VENDORS:
                found.add(_DRIVER_VENDORS[lower])
                continue
            for word in re.split(r"[^a-z0-9]+", lower):
                if word in _NAME_WORDS:
                    found.add(_NAME_WORDS[word])
    return frozenset(found)


def session_type() -> str:
    """``"wayland"``, ``"x11"`` or ``""`` when the session does not say."""
    if _is_wayland():
        return "wayland"
    # DISPLAY alone is not enough: an X11-only sandbox on Wayland has it too.
    if os.environ.get("XDG_SESSION_TYPE", "").strip().lower() == "x11":
        return "x11"
    return ""


# --------------------------------------------------------------------------- #
# rules
# --------------------------------------------------------------------------- #

def _prefix(facts: Facts) -> list[str] | None:
    # Read as launch_check reads it: with no %command% every word is a game
    # argument, so nothing is "before" it and no word or variable counts.
    if not facts.launch_options_readable:
        return None
    return split_line(facts.launch_options)[0]


def _basename(word: str) -> str:
    return word.rsplit("/", 1)[-1]


def _uses_proton(when: When) -> bool:
    return bool(when.proton_family) or when.proton_major_min is not None or when.proton_major_max is not None


def _runner(facts: Facts) -> str:
    """``"proton"``, ``"wine"`` or ``""`` (unknown) for ``when.runner``.

    A Steam game that is not native runs through Proton, unless a Steam
    Linux Runtime is forced for it. A Non-Steam shortcut runs through Proton
    only when a build is forced for it; without one Steam starts it as it is.
    """
    if facts.runner:
        return facts.runner
    if facts.launcher != "steam" or facts.native or is_steam_runtime(facts.compat_tool):
        return ""
    if facts.steam_app or facts.compat_tool:
        return "proton"
    return ""


def _words_and_keys(facts: Facts) -> tuple[set[str], set[str]] | None:
    """The command names and variable names a game is started with; None when not known.

    Steam: the words before ``%command%`` in the launch options. Heroic: the
    command names of the wrapper list and the names in the environment list.
    """
    if facts.launcher == "heroic":
        if not facts.launch_options_readable:
            return None
        words = {_basename(exe.strip()) for exe in facts.wrappers if exe.strip()}
        return words, {key for key, _ in facts.env}
    if facts.launcher != "steam":
        return None
    prefix = _prefix(facts)
    if prefix is None:
        return None
    return {_basename(w) for w in prefix_commands(prefix)}, {w.split("=", 1)[0] for w in prefix_env(prefix)}


def when_holds(when: When, facts: Facts) -> bool:
    """True when every condition set in ``when`` holds; an unset one holds, an unknown fact never does."""
    if when.gpu_vendor and not facts.gpu_vendors & set(when.gpu_vendor):
        return False
    if when.runner and _runner(facts) not in when.runner:
        return False
    if when.session and facts.session not in when.session:
        return False
    if when.proton_family and facts.proton_family not in when.proton_family:
        return False
    major = facts.proton_major
    if when.proton_major_min is not None and (major is None or major < when.proton_major_min):
        return False
    if when.proton_major_max is not None and (major is None or major > when.proton_major_max):
        return False
    if when.launch_has or when.env_set or when.env_unset:
        known = _words_and_keys(facts)
        if known is None:
            return False
        words, keys = known
        if not all(word in words for word in when.launch_has):
            return False
        if not all(key in keys for key in when.env_set):
            return False
        if any(key in keys for key in when.env_unset):
            return False
    return True


def _setting_evidence(when: When, facts: Facts) -> str:
    """The setting that satisfied a rule that matched without a log line."""
    if facts.launcher == "heroic":
        shown = [exe.strip() for exe in facts.wrappers if _basename(exe.strip()) in when.launch_has]
        shown += [f"{k}={v}" for k, v in facts.env if k in when.env_set]
        if shown:
            return "  ".join(dict.fromkeys(shown))
        return facts.compat_tool if _uses_proton(when) or when.runner else ""
    prefix = _prefix(facts) or []
    shown = [w for w in prefix_commands(prefix) if _basename(w) in when.launch_has]
    shown += [w for w in prefix_env(prefix) if w.split("=", 1)[0] in when.env_set]
    if shown:
        return " ".join(dict.fromkeys(shown))
    if _uses_proton(when):
        return facts.compat_tool
    return ""


def rule_finding(rule: Rule, facts: Facts) -> Finding | None:
    """The finding ``rule`` gives for ``facts``, or None when any part of its match fails."""
    # Only a launcher someone checked the rule for (docs/fix-pack.md, launchers).
    if facts.launcher not in rule.launchers:
        return None
    if rule.app_ids and facts.app_id not in rule.app_ids:
        return None
    if facts.native and (rule.log or _uses_proton(rule.when)):
        return None
    if not when_holds(rule.when, facts):
        return None
    if rule.log:
        if facts.log_lines is None:
            return None
        line = match_log(rule, facts.log_lines)
        if line is None:
            return None
        evidence, origin = line[:_MAX_EVIDENCE], "log"
    else:
        evidence, origin = _setting_evidence(rule.when, facts), "pack"
    if rule.origin == "user":
        origin = "user"
    return Finding(
        id=rule.id,
        severity=rule.severity,
        title=rule.title,
        cause=rule.cause,
        evidence=evidence,
        fix="",
        source=rule.source,
        origin=origin,
        actions=tuple(rule.actions),
        from_log=bool(rule.log),
    )


# --------------------------------------------------------------------------- #
# the list
# --------------------------------------------------------------------------- #

def _check_evidence(actions: Sequence[Action], facts: Facts) -> str:
    kinds = {a.type for a in actions}
    if kinds & _LAUNCH_ACTIONS:
        if facts.launcher == "heroic":
            return "  ".join(exe.strip() for exe in facts.wrappers if exe.strip())
        return facts.launch_options
    if "default_proton" in kinds:
        return facts.compat_tool
    return ""


def _launch_rows(launch_findings: Sequence[dict[str, Any]], facts: Facts) -> list[Finding]:
    rows: list[Finding] = []
    for index, raw in enumerate(launch_findings):
        fid = str(raw.get("id") or f"check-{index}")
        if facts.native and fid.startswith(_PROTON_ONLY_IDS):
            continue
        actions = tuple(raw.get("actions") or ())
        rows.append(Finding(
            id=fid,
            severity=_LEVELS.get(str(raw.get("level", "")), "context"),
            title=str(raw.get("title", "")),
            cause=str(raw.get("detail", "")),
            evidence=_check_evidence(actions, facts),
            fix=str(raw.get("fix", "")),
            source="",
            origin="check",
            actions=actions,
        ))
    return rows


def _context(
    fid: str, title: str, cause: str, evidence: str = "", actions: tuple[Action, ...] = (), *,
    from_log: bool = False,
) -> Finding:
    return Finding(fid, "context", title, cause, evidence, "", "", "log", actions, from_log=from_log)


def _unrecognised_rows(facts: Facts, rule_matched_log: bool) -> list[Finding]:
    if rule_matched_log or not facts.log_lines:
        return []
    problems = [line.strip() for line in facts.log_lines if proton_log.is_problem_line(line)]
    if not problems:
        return []
    count = len(problems)
    if count == 1:
        title = "1 line in the log looks like a problem ProtonShift does not recognise"
    else:
        title = f"{count} lines in the log look like problems ProtonShift does not recognise"
    return [_context(
        "log-unrecognised", title,
        "They may still explain the trouble. Read them in the log, or search the web for them "
        "together with the game's name.",
        evidence=problems[0][:_MAX_EVIDENCE], from_log=True,
    )]


def _heroic_log_rows(facts: Facts, rule_matched_log: bool) -> list[Finding]:
    if facts.log_unreadable:
        return [_context(
            "log-unreadable", "Could not read Heroic's log for this game",
            "Heroic keeps a log of the game's last start, but ProtonShift could not open it (when ProtonShift "
            "runs as a Flatpak it may not be allowed to see that folder), so only the settings were checked.",
            evidence=facts.log_path,
        )]
    if facts.log_lines is None:
        if facts.log_enabled is False:
            return []  # the launch check already says verbose logs are off
        return [_context(
            "log-waiting", "There is no Heroic log for this game yet",
            "Heroic writes a log each time the game starts. Run the game once from Heroic, then diagnose "
            "again, so Diagnose can recognise more problems.",
        )]
    when = f", last written {facts.log_modified}" if facts.log_modified else ""
    cause = (f"Diagnose read the end of Heroic's log of the game's last start{when}. If the game has failed "
             "since then, run it again from Heroic and diagnose again so the log is current.")
    if facts.log_enabled is False:
        cause += " Verbose logs are off now, so a new log will not hold what the game itself printed."
    title = "Read Heroic's launch log"
    if facts.log_modified:
        title += f" written {facts.log_modified}"
    return [_context("log-read", title, cause, evidence=facts.log_path, from_log=True),
            *_unrecognised_rows(facts, rule_matched_log)]


def _log_rows(facts: Facts, rule_matched_log: bool) -> list[Finding]:
    if facts.native or facts.launcher == "lutris":
        return []
    if facts.launcher == "heroic":
        return _heroic_log_rows(facts, rule_matched_log)
    readable = facts.launch_options_readable
    logging_on = readable and proton_log.logging_enabled(facts.launch_options)
    if facts.log_lines is None:
        if not facts.steam_app:
            return []
        if logging_on:
            return [_context(
                "log-waiting", "There is no Proton log for this game yet",
                "Proton logging is on, but no log has been written yet. Run the game once, then diagnose "
                "again.",
            )]
        return [_context(
            "log-off", "There is no Proton log for this game",
            "Proton writes a log of what happens while the game starts only when logging is on. Turn it on, "
            "run the game once, then diagnose again, so Diagnose can recognise more problems.",
            actions=(Action("env", key="PROTON_LOG", value="1"),) if readable else (),
        )]

    rows: list[Finding] = []
    # The path is the row's evidence; repeating it in the sentence only made the row longer.
    when = f", last written {facts.log_modified}" if facts.log_modified else ""
    cause = (f"Diagnose read the end of the Proton log{when}. If the game has failed since then, run it "
             "again and diagnose again so the log is current.")
    if readable and not logging_on:
        cause += " Logging is off now, so this log is from an earlier run."
    title = "Read the Proton log"
    if facts.log_modified:
        title += f" written {facts.log_modified}"
    rows.append(_context("log-read", title, cause, evidence=facts.log_path, from_log=True))
    rows.extend(_unrecognised_rows(facts, rule_matched_log))
    return rows


def _system_rows(checks: Sequence[Check], facts: Facts) -> list[Finding]:
    rows: list[Finding] = []
    for check in checks:
        if facts.native and check.id == "disk-prefix":
            continue  # a native game has no Proton prefix
        if check.state == system_checks.PROBLEM:
            # Proton needs Vulkan to start at all; a native game may still run on OpenGL.
            severity = "blocking" if check.id == "vulkan" and not facts.native else "likely"
        elif check.state == system_checks.OK:
            severity = "ok"
        else:
            severity = "context"
        rows.append(Finding(check.id, severity, check.title, check.detail, "", check.fix, "", "system", (),
                            about_pc=check.id in system_checks.MACHINE_CHECK_IDS))
    return rows


def _rank(finding: Finding) -> int:
    try:
        return SEVERITY_ORDER.index(finding.severity)
    except ValueError:
        return len(SEVERITY_ORDER)


def diagnose(
    facts: Facts,
    *,
    rules: Sequence[Rule],
    launch_findings: Sequence[dict[str, Any]],
    checks: Sequence[Check],
) -> list[Finding]:
    """Every finding for one game, most serious first.

    Built in origin order (launch check, log, rules, system), deduplicated by
    id with the first one kept, then sorted by severity; the sort is stable, so
    origin order holds within a severity.
    """
    rule_rows = [f for f in (rule_finding(rule, facts) for rule in rules) if f is not None]
    rule_matched_log = any(f.origin == "log" for f in rule_rows)
    built = [
        *_launch_rows(launch_findings, facts),
        *_log_rows(facts, rule_matched_log),
        *rule_rows,
        *_system_rows(checks, facts),
    ]
    seen: set[str] = set()
    unique: list[Finding] = []
    for finding in built:
        if finding.id in seen:
            continue
        seen.add(finding.id)
        unique.append(finding)
    return sorted(unique, key=_rank)


def _count(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def summarize(findings: Sequence[Finding]) -> str:
    """One sentence for the top of the dialog, the most serious count first."""
    blocking = sum(1 for f in findings if f.severity == "blocking")
    likely = sum(1 for f in findings if f.severity == "likely")
    advice = sum(1 for f in findings if f.severity == "advice")
    if blocking:
        text = _count(blocking, "problem", "problems") + " that will stop the game from starting"
        if likely:
            text += f", {likely} more worth a look"
        return text + "."
    if likely:
        return f"Nothing blocks the launch. {_count(likely, 'thing', 'things')} worth a look."
    if advice:
        return f"No problems found. {_count(advice, 'suggestion', 'suggestions')} you can try."
    return "No problems found."


def to_row(f: Finding, *, markers: bool = False) -> dict[str, object]:
    """A finding as plain str/bool/list values, safe to hand to QML.

    ``markers`` adds ``aboutPc`` (the finding is about this computer, not the
    game) and ``fromLog`` (it rests on the game's log). They are opt-in so the
    row keeps the shape older callers read.
    """
    row: dict[str, object] = {
        "id": f.id,
        "severity": f.severity,
        "title": f.title,
        "cause": f.cause,
        "evidence": f.evidence,
        "fix": f.fix,
        "source": f.source,
        "origin": f.origin,
        "manual": [a.text for a in f.actions if a.type == "manual"],
        "canApply": any(a.type != "manual" for a in f.actions),
    }
    if markers:
        row["aboutPc"] = f.about_pc
        row["fromLog"] = f.from_log
    return row


# --------------------------------------------------------------------------- #
# gathering (disk)
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class Report:
    app_id: str
    findings: list[Finding]
    summary: str
    # Current settings, None when unreadable. For a shortcut: its launch
    # options and the Proton build forced for it, for planning only. For a
    # Heroic game: a HeroicState (plan it with fix_apply.plan_for). Lutris: None.
    state: GameState | HeroicState | None
    can_apply: bool  # False for shortcuts, Lutris games and unreadable configs
    steam_running: bool | None
    log_path: str
    paths: tuple[Path | None, Path | None]  # (localconfig.vdf, config.vdf) for apply/undo; Steam only
    native: bool = False  # diagnosed as a native Linux game (guess_native, or the caller said so)
    source: str = "steam"  # "steam" | "shortcut" | "heroic" | "lutris"
    # Whether the game's own settings could be read at all, and why not when not.
    settings_readable: bool = True
    settings_reason: str = ""
    log_modified_at: float | None = None  # the log's modification time (epoch seconds) when there is a log
    launcher_running: bool | None = None  # Steam, or Heroic; None when unknown (always for Lutris)


def _quiet(read: Callable[[], T], fallback: T) -> T:
    # Diagnose has to open whatever is broken on this machine; a failed read
    # becomes an unknown fact, which the rules already treat as "does not hold".
    try:
        return read()
    except Exception:  # noqa: BLE001
        return fallback


def _installed_runtimes(root: Path | None) -> list[str]:
    # Tools (Proton builds, runtimes) are hidden from the game list, so their
    # manifests are looked for directly.
    if root is None:
        return []
    found: list[str] = []
    for lib in steam._find_libraryfolders(root):
        for runtime_id, _name in launch_check.ANTICHEAT_RUNTIMES.values():
            if (lib / "steamapps" / f"appmanifest_{runtime_id}.acf").exists():
                found.append(runtime_id)
    return found


# --------------------------------------------------------------------------- #
# the machine: read once, shared by every game
# --------------------------------------------------------------------------- #

# Names the checks look up on the PATH. Inside ProtonShift's Flatpak such a
# lookup asks the host (a process), so these are looked up once, up front.
_COMMON_TOOLS = (*KNOWN_COMMANDS, *(need[0] for need in launch_check.ENV_NEEDS.values()),
                 "gamemoderun", "mangohud", "umu-run", "wine")


class ToolLookup:
    """``tool_exists`` for the checks, asking :func:`tool_check.is_tool_available` once per name.

    Outside a Flatpak that lookup starts no process. Inside ProtonShift's
    Flatpak it asks the host once per name; the common names are asked while
    the machine is gathered, so a game whose wrapper is one of them costs
    nothing, and an uncommon wrapper costs one host lookup the first time.
    """

    def __init__(self) -> None:
        self._known: dict[str, bool] = {}

    def __call__(self, name: str) -> bool:
        if name not in self._known:
            self._known[name] = bool(_quiet(lambda: tool_check.is_tool_available(name), False))
        return self._known[name]


@dataclass(frozen=True)
class Machine:
    """Everything Diagnose needs that does not depend on the game, read once by :func:`gather_machine`.

    A map that could not be read is None, never empty: an empty map means
    the file was read and holds nothing for any game.
    """

    steam_root: Path | None = None
    localconfig: Path | None = None
    config_vdf: Path | None = None
    launch_options: Mapping[str, object] | None = None  # app id -> LaunchOptions; None = unreadable
    compat_tools: Mapping[str, object] | None = None  # app id -> forced tool; None = unreadable
    steam_files: bool = False  # both files exist, so a Steam game's settings can be written
    available_tools: tuple[str, ...] = ("",)
    runtimes: tuple[str, ...] = ()
    gpu_vendors: frozenset[str] = frozenset()
    session: str = ""
    rules: tuple[Rule, ...] = ()  # the bundled pack
    steam_flavor: str = "unknown"
    host_checks: tuple[Check, ...] = ()  # Vulkan and 32-bit Vulkan with this computer's drivers
    steam_running: bool | None = None
    heroic_running: bool | None = None
    heroic_root: Path | None = None
    heroic_flatpak: bool = False
    lutris_proton_dirs: tuple[Path, ...] | None = None  # None = Steam's library list unreadable
    # slug -> game; None = read Lutris's list the first time a Lutris game is checked.
    lutris_games: Mapping[str, LutrisGame] | None = field(default=None, compare=False, repr=False)
    tool_exists: Callable[[str], bool] = field(default_factory=ToolLookup, compare=False, repr=False)
    sandboxed: bool = False  # ProtonShift itself runs as a Flatpak
    host_root: Path = steam.FLATPAK_HOST_ROOT  # where the host's /usr is seen from the sandbox
    _later: dict[str, Any] = field(default_factory=dict, compare=False, repr=False)

    def lutris_game(self, slug: str) -> LutrisGame | None:
        """The Lutris game with this slug; Lutris's list is read once, when first needed."""
        games = self.lutris_games
        if games is None:
            if "lutris" not in self._later:
                self._later["lutris"] = _quiet(lambda: {g.app_id: g for g in lutris.discover_lutris_games()}, {})
            games = self._later["lutris"]
        return games.get(slug)


def gather_machine(*, run: Callable[..., Any] | None = None) -> Machine:
    """Read everything that does not depend on the game. Never raises; a failed read is an unknown."""
    run = run or host.host_run
    root = _quiet(steam.get_steam_root, None)
    localconfig = _quiet(lambda: steam.get_localconfig_path(root), None) if root else None
    config_vdf = compat_tool.get_config_vdf_path(root) if root else None
    launch_options = _quiet(lambda: vdf_config.read_all_launch_options(localconfig), None) if localconfig else None
    compat_tools = _quiet(lambda: vdf_config.read_all_compat_tools(config_vdf), None) if config_vdf else None
    steam_files = bool(localconfig and config_vdf and _quiet(
        lambda: localconfig.is_file() and config_vdf.is_file(), False))

    sandboxed = bool(_quiet(host.in_flatpak, False))
    lookup = ToolLookup()
    if sandboxed:
        for name in _COMMON_TOOLS:
            lookup(name)

    heroic_root = _quiet(heroic.resolve_heroic_root, None)
    proton_dirs = _quiet(lutris.proton_search_dirs, None)
    return Machine(
        steam_root=root,
        localconfig=localconfig,
        config_vdf=config_vdf,
        launch_options=launch_options,
        compat_tools=compat_tools,
        steam_files=steam_files,
        available_tools=tuple(_quiet(lambda: steam.get_available_proton_tools(root), [""])),
        runtimes=tuple(_quiet(lambda: _installed_runtimes(root), [])),
        gpu_vendors=_quiet(lambda: gpu_vendors(gpu.get_gpu_info()), frozenset()),
        session=_quiet(session_type, ""),
        rules=tuple(_quiet(lambda: fix_pack.load_bundled_pack().rules, [])),
        steam_flavor=_quiet(lambda: system_checks.steam_flavor(root), "unknown"),
        host_checks=tuple(_quiet(lambda: system_checks.machine_checks(flavor="native", run=run), [])),
        steam_running=_quiet(lambda: system_checks.steam_running(run), None),
        heroic_running=_quiet(lambda: heroic_log.heroic_running(run), None),
        heroic_root=heroic_root,
        heroic_flatpak=bool(heroic_root and _quiet(lambda: heroic.is_flatpak_root(heroic_root), False)),
        lutris_proton_dirs=tuple(proton_dirs) if proton_dirs is not None else None,
        tool_exists=lookup,
        sandboxed=sandboxed,
    )


def _machine_rows(machine: Machine, flatpak: bool, launcher: str) -> list[Check]:
    """The Vulkan checks for a game of ``launcher``: unknown (and nothing run) when it is a Flatpak."""
    if flatpak:
        return _quiet(lambda: system_checks.machine_checks(flavor="flatpak", launcher=launcher), [])
    return list(machine.host_checks)


def _game_rows(install: Path | None, prefix: Path | None) -> list[Check]:
    return _quiet(lambda: system_checks.game_checks(install_path=install, prefix_path=prefix), [])


# --------------------------------------------------------------------------- #
# ProtonShift's own Flatpak
# --------------------------------------------------------------------------- #

# What --filesystem=host-os shows of the host under /run/host.
_HOST_OS_DIRS = frozenset({"usr", "bin", "sbin", "lib", "lib32", "lib64"})
# What a Flatpak Heroic sees from its own runtime (heroic_check's sandbox folders).
_HEROIC_SANDBOX_DIRS = frozenset({"usr", "app", "bin", "sbin", "lib", "lib32", "lib64", "etc"})


def host_view(path: str | Path, machine: Machine) -> Path | None:
    """Where ProtonShift can test whether a host path exists, or None when it cannot.

    Outside a Flatpak, the path itself. Inside ProtonShift's Flatpak, the
    sandbox has its own /usr and /etc: a path under the folders host-os shows
    is tested under ``/run/host`` (when that is visible); one under the home
    folder is tested as is (the home is shared); anywhere else only an
    existing path is trusted, since the sandbox may simply not see the place.
    """
    p = Path(path)
    if not machine.sandboxed or not p.is_absolute():
        return p
    parts = p.parts
    top = parts[1] if len(parts) > 1 else ""
    if top in _HOST_OS_DIRS:
        visible = _quiet(lambda: (machine.host_root / "usr").is_dir(), False)
        return machine.host_root / p.relative_to("/") if visible else None
    home = Path.home()
    if p == home or home in p.parents:
        return p
    return p if _quiet(p.exists, False) else None


def _host_text(text: str, machine: Machine) -> str:
    """A finding's text with the sandbox's view of host paths put back as the user knows them."""
    if not machine.sandboxed:
        return text
    return text.replace(str(machine.host_root) + "/", "/")


def _unchecked(fid: str, title: str, detail: str) -> dict[str, Any]:
    return launch_check.finding("info", title, detail, id=fid)


def _blind(rows: list[dict[str, Any]], ids: Iterable[str], replacement: dict[str, Any]) -> list[dict[str, Any]]:
    """``rows`` with those whose id starts with one of ``ids`` replaced by one "could not check" row."""
    starts = tuple(ids)
    kept = [r for r in rows if not str(r.get("id", "")).startswith(starts)]
    if len(kept) == len(rows):
        return rows
    return [*kept, replacement]


_SANDBOX_SEES_NOT = "ProtonShift runs as a Flatpak, and its sandbox cannot see {what}, so this could not be checked."


# --------------------------------------------------------------------------- #
# which game
# --------------------------------------------------------------------------- #

SOURCES = ("steam", "shortcut", "heroic", "lutris")


@dataclass(frozen=True)
class GameRef:
    """One game of any launcher, with what the library knows about it.

    ``source`` is one of :data:`SOURCES`. Paths are as the library shows them
    ("" when unknown). ``shortcut_options`` holds a Non-Steam shortcut's launch
    options (Steam keeps them in the shortcut). ``store`` is a Heroic game's
    store (``epic``, ``gog``, ``amazon``, ``sideload``), which names its log.
    ``lutris`` is the Lutris game when the caller has it; otherwise it is
    found again by its slug (``app_id``) among the games the machine read.
    """

    source: str
    app_id: str
    install_path: str = ""
    prefix_path: str = ""
    native: bool = False
    shortcut_options: str | None = None
    protondb_tier: str = ""
    store: str = ""
    lutris: LutrisGame | None = field(default=None, compare=False, hash=False, repr=False)

    @classmethod
    def from_row(cls, row: Mapping[str, Any], *, protondb_tier: str = "") -> GameRef:
        """A ref from a library row as ``controllers/games_controller.py`` builds it."""
        source = str(row.get("source") or "steam")
        return cls(
            source=source,
            app_id=str(row.get("appId") or ""),
            install_path=str(row.get("installPath") or ""),
            prefix_path=str(row.get("compatdataPath") or ""),
            native=source == "heroic" and row.get("prefixKind") == "none",
            shortcut_options=str(row.get("launchOptions") or "") if source == "shortcut" else None,
            protondb_tier=protondb_tier,
            store=str(row.get("store") or "") if source == "heroic" else "",
        )


def _path(text: str) -> Path | None:
    return Path(text) if text else None


# --------------------------------------------------------------------------- #
# gathering one game
# --------------------------------------------------------------------------- #

def _read_log(log_file: Path | None) -> tuple[tuple[str, ...] | None, str, float | None, bool]:
    """``(lines, modified label, modified time, unreadable)``; no log is ``(None, "", None, False)``."""
    if log_file is None:
        return None, "", None, False
    try:
        lines = tuple(proton_log.read_tail(log_file).text.splitlines())
        mtime = log_file.stat().st_mtime
    except FileNotFoundError:
        return None, "", None, False
    except (OSError, ValueError):
        return None, "", None, True
    return lines, proton_log.modified_label(log_file), mtime, False


def _collect_steam(ref: GameRef, machine: Machine) -> Report:
    app_id = ref.app_id
    steam_app = ref.source == "steam"
    if steam_app:
        readable, options = False, ""
        if machine.localconfig and machine.launch_options is not None:
            readable, options = True, machine.launch_options.get(app_id, "")
    else:
        readable, options = True, ref.shortcut_options or ""
    if not isinstance(options, str):
        readable, options = False, ""
    tool: object = ""
    tool_known = machine.config_vdf is not None and machine.compat_tools is not None
    if tool_known and machine.compat_tools is not None:
        tool = machine.compat_tools.get(app_id, "")
    tool_known = tool_known and isinstance(tool, str)
    tool = tool if tool_known and isinstance(tool, str) else ""

    install = _path(ref.install_path)
    prefix = _path(ref.prefix_path)
    native = ref.native
    if steam_app and not native:
        # The library has no native flag for Steam games, so it is guessed here.
        native = _quiet(lambda: guess_native(tool if tool_known else None, prefix, install), False)
    family, major = proton_facts(tool, native)
    available = list(machine.available_tools)
    if steam_provides(tool) and tool not in available:
        # Steam downloads its own Proton builds and runtimes when a game needs
        # one, and their internal names are not on disk to compare with, so
        # they are never reported as gone.
        available.append(tool)
    launch_findings = _quiet(lambda: launch_check.check_launch(
        launch_options=options,
        launch_options_readable=readable,
        compat_tool=tool,
        available_tools=available,
        install_path=install,
        prefix_path=prefix,
        installed_app_ids=list(machine.runtimes),
        tool_exists=machine.tool_exists,
        protondb_tier=ref.protondb_tier,
    ), [])

    log_file = None if native else proton_log.log_path(app_id)
    log_lines, log_modified, log_mtime, _unreadable = _read_log(log_file)
    facts = Facts(
        app_id=app_id,
        steam_app=steam_app,
        native=native,
        launch_options=options,
        launch_options_readable=readable,
        compat_tool=tool,
        proton_family=family,
        proton_major=major,
        gpu_vendors=machine.gpu_vendors,
        session=machine.session,
        log_lines=log_lines,
        log_modified=log_modified,
        log_path=steam.host_display_path(log_file) if log_lines is not None and log_file else "",
    )
    checks = [*_machine_rows(machine, machine.steam_flavor == "flatpak", "Steam"), *_game_rows(install, prefix)]
    rules = [*machine.rules, *_quiet(lambda: fix_pack.user_rules(app_id), [])]
    findings = diagnose(facts, rules=rules, launch_findings=launch_findings, checks=checks)

    state: GameState | None
    if steam_app:
        lo = machine.launch_options.get(app_id, "") if machine.launch_options is not None else None
        ct = machine.compat_tools.get(app_id, "") if machine.compat_tools is not None else None
        state = GameState(lo, ct) if (machine.steam_files and isinstance(lo, str) and isinstance(ct, str)) else None
    else:
        # ProtonShift cannot write a shortcut, but a plan still has to start
        # from its real Proton build, or "use Steam's default" looks done.
        state = GameState(launch_options=options, compat_tool=tool)
    return Report(
        app_id=app_id,
        findings=findings,
        summary=summarize(findings),
        state=state,
        can_apply=steam_app and state is not None,
        steam_running=machine.steam_running,
        log_path=str(log_file) if log_file else "",
        paths=(machine.localconfig, machine.config_vdf),
        native=native,
        source=ref.source,
        settings_readable=readable,
        settings_reason="" if readable else "Steam's settings for this game could not be read",
        log_modified_at=log_mtime,
        launcher_running=machine.steam_running,
    )


def _heroic_view(
    settings: heroic_config.HeroicLaunchSettings | None, install: Path | None, machine: Machine,
) -> tuple[heroic_config.HeroicLaunchSettings | None, Path | None, list[tuple[tuple[str, ...], dict[str, Any]]]]:
    """The settings and install folder as ProtonShift can test them, and what it cannot test.

    Outside a Flatpak nothing changes. Inside ProtonShift's Flatpak a build or
    wrapper under /usr is tested under /run/host; a wrapper ProtonShift cannot
    see becomes relative, which ``check_heroic`` reports as could not check;
    a build or install folder it cannot see is listed, so its findings are
    replaced with a could-not-check row.
    """
    blind: list[tuple[tuple[str, ...], dict[str, Any]]] = []
    if not machine.sandboxed:
        return settings, install, blind

    def own(value: str) -> bool:
        # A Flatpak Heroic's /usr is its own runtime's: check_heroic says it could not check those.
        parts = Path(value).parts
        return machine.heroic_flatpak and len(parts) > 1 and parts[1] in _HEROIC_SANDBOX_DIRS

    if install is not None:
        seen = host_view(install, machine)
        if seen is None:
            blind.append((("heroic-install-",), _unchecked(
                "heroic-install-unchecked", "Could not check the game's folder",
                _SANDBOX_SEES_NOT.format(what=str(install)))))
        install = seen
    if settings is None:
        return settings, install, blind

    def wine_view(wine: heroic_config.HeroicWine | None) -> heroic_config.HeroicWine | None:
        if wine is None:
            return None
        paths = {}
        for label in ("bin", "wineserver"):
            value = getattr(wine, label)
            if not value or own(value):
                continue
            seen = host_view(value, machine)
            if seen is None:
                return None
            paths[label] = str(seen)
        return heroic_config.HeroicWine(wine.name, paths.get("bin", wine.bin), wine.type,
                                        paths.get("wineserver", wine.wineserver), wine.lib, wine.lib32)

    wine = wine_view(settings.wine)
    if settings.wine is not None and wine is None:
        kind = "Proton" if settings.wine.type == "proton" else "Wine"
        blind.append((("heroic-wine-",), _unchecked(
            "heroic-wine-unchecked", f"Could not check the {kind} build: {settings.wine.name}",
            _SANDBOX_SEES_NOT.format(what="the folder this build is in"))))
        wine = settings.wine
    default = wine_view(settings.default_wine) or settings.default_wine
    wrappers = []
    for exe, args in settings.wrappers:
        name = exe.strip()
        if name.startswith("/") and not own(name):
            seen = host_view(name, machine)
            # A relative path is one check_heroic says it could not check.
            name = str(seen) if seen is not None else "./" + name.rsplit("/", 1)[-1]
        wrappers.append((name, args))
    return (heroic_config.HeroicLaunchSettings(
        env=settings.env, wrappers=tuple(wrappers), launcher_args=settings.launcher_args, wine=wine,
        own_wine=settings.own_wine, default_wine=default, verbose_logs=settings.verbose_logs,
        use_game_mode=settings.use_game_mode, show_mangohud=settings.show_mangohud,
        target_exe=settings.target_exe, wine_prefix=settings.wine_prefix, exists=settings.exists,
    ), install, blind)


def _sandbox_rows(
    rows: list[dict[str, Any]], blind: list[tuple[tuple[str, ...], dict[str, Any]]], machine: Machine,
) -> list[dict[str, Any]]:
    for ids, replacement in blind:
        rows = _blind(rows, ids, replacement)
    if machine.sandboxed:
        rows = [{**r, **{k: _host_text(r[k], machine) for k in ("title", "detail", "fix") if isinstance(r.get(k), str)}}
                for r in rows]
    return rows


def _collect_heroic(ref: GameRef, machine: Machine) -> Report:
    app_id = ref.app_id
    native = ref.native
    install = _path(ref.install_path)
    prefix = _path(ref.prefix_path)
    settings = _quiet(lambda: heroic_config.read_launch_settings(app_id), None)
    shown_settings, shown_install, blind = _heroic_view(settings, install, machine)
    rows = _quiet(lambda: heroic_check.check_heroic(
        settings=shown_settings, install_path=shown_install, is_native=native,
        flatpak=machine.heroic_flatpak, tool_exists=machine.tool_exists,
    ), [])
    rows = _sandbox_rows(rows, blind, machine)

    wine = settings.wine if settings is not None else None
    runner = "" if native or wine is None else {"proton": "proton", "wine": "wine"}.get(wine.type, "")
    family, major = heroic_proton_facts(wine.name) if runner == "proton" and wine is not None else ("", None)

    game = heroic.HeroicGame(app_id=app_id, name="", store=ref.store, install_path=install, prefix_path=prefix,
                             platform="linux" if native else "windows")
    log_file = None
    if not native and machine.heroic_root is not None:
        log_file = _quiet(lambda: heroic_log.log_path(game, machine.heroic_root), None)
    log_lines, log_modified, log_mtime, unreadable = _read_log(log_file)
    facts = Facts(
        app_id=app_id,
        steam_app=False,
        native=native,
        launch_options="",
        launch_options_readable=settings is not None,
        compat_tool=wine.name if wine is not None else "",
        proton_family=family,
        proton_major=major,
        gpu_vendors=machine.gpu_vendors,
        session=machine.session,
        log_lines=log_lines,
        log_modified=log_modified,
        log_path=steam.host_display_path(log_file) if log_file is not None and (log_lines is not None or unreadable)
        else "",
        launcher="heroic",
        runner=runner,
        wrappers=tuple(exe for exe, _ in settings.wrappers) if settings is not None else (),
        env=tuple(settings.env) if settings is not None else (),
        log_enabled=settings.verbose_logs if settings is not None else None,
        log_unreadable=unreadable,
    )
    checks = [*_machine_rows(machine, machine.heroic_flatpak, "Heroic"), *_game_rows(install, prefix)]
    rules = [r for r in machine.rules if "heroic" in r.launchers]
    findings = diagnose(facts, rules=rules, launch_findings=rows, checks=checks)

    state = fix_apply.heroic_state(settings)
    if settings is not None:
        reason = ""
    elif machine.heroic_root is None:
        reason = "Heroic was not found on this computer"
    else:
        reason = "Heroic's settings file could not be read"
    return Report(
        app_id=app_id,
        findings=findings,
        summary=summarize(findings),
        state=state,
        can_apply=state is not None and snapshots.heroic_id_ok(app_id),
        steam_running=machine.steam_running,
        log_path=str(log_file) if log_file is not None else "",
        paths=(None, None),
        native=native,
        source="heroic",
        settings_readable=settings is not None,
        settings_reason=reason,
        log_modified_at=log_mtime,
        launcher_running=machine.heroic_running,
    )


def _under_home(path: Path) -> bool:
    home = Path.home()
    return path == home or home in path.parents


def _lutris_blind(game: LutrisGame, config: lutris_config.LutrisConfig | None,
                  machine: Machine) -> list[tuple[tuple[str, ...], dict[str, Any]]]:
    """Inside ProtonShift's Flatpak: the Lutris findings that rest on a place the sandbox cannot see.

    ``check_lutris`` tests system paths (``/usr/lib/wine-*``, ``/opt/wine-*``,
    umu in ``/usr/share``) as given, and the sandbox has its own of those, so
    any verdict about a path outside the home folder becomes could not check.
    """
    if not machine.sandboxed:
        return []
    out: list[tuple[tuple[str, ...], dict[str, Any]]] = []

    def outside(text: str) -> bool:
        p = Path(os.path.expanduser(text))
        return p.is_absolute() and not _under_home(p)

    directory = game.directory
    if directory and outside(directory):
        out.append((("lutris-folder-",), _unchecked(
            "lutris-folder-unchecked", "Could not check the game folder", _SANDBOX_SEES_NOT.format(what=directory))))
    if config is None:
        return out
    exe = config.exe.strip()
    if exe and (outside(exe) or (not Path(os.path.expanduser(exe)).is_absolute() and directory and outside(directory))):
        out.append((("lutris-exe-",), _unchecked(
            "lutris-exe-unchecked", "Could not check the game's program", _SANDBOX_SEES_NOT.format(what=exe))))
    if game.runner == "wine":
        out.append((("lutris-wine-gone",), _unchecked(
            "lutris-wine-unchecked", f"Could not check the Wine build: {config.wine_version or 'the default'}",
            _SANDBOX_SEES_NOT.format(what="every folder Lutris finds Wine builds in"))))
        version = config.wine_version
        system = version in lutris_check.SYSTEM_WINE_PATHS or (version.startswith("System ") and "/" not in version)
        custom = version == "custom" and outside(config.custom_wine_path)
        if system or custom:
            out.append((("lutris-wine-ok",), _unchecked(
                "lutris-wine-unchecked", f"Could not check the Wine build: {version}",
                _SANDBOX_SEES_NOT.format(what="where this build is installed"))))
        out.append((("lutris-umu-missing",), _unchecked(
            "lutris-umu-unchecked", "Could not check for umu",
            _SANDBOX_SEES_NOT.format(what="every folder Lutris looks for umu in"))))
        if config.prefix and outside(config.prefix):
            ids = ("lutris-prefix-ok", "lutris-prefix-none", "lutris-prefix-broken-link")
            out.append((ids, _unchecked(
                "lutris-prefix-unchecked", "Could not check the Wine prefix",
                _SANDBOX_SEES_NOT.format(what=config.prefix))))
    command = config.prefix_command.strip()
    if command:
        try:
            first = shlex.split(os.path.expandvars(command))[0]
        except (ValueError, IndexError):
            first = ""
        if "/" in first and outside(first):
            out.append((("lutris-prefix-command-ok", "lutris-prefix-command-missing"), _unchecked(
                "lutris-prefix-command-unchecked", "Could not check the command prefix",
                _SANDBOX_SEES_NOT.format(what=first))))
    return out


def _lutris_unknown(ref: GameRef, machine: Machine, reason: str, findings: list[Finding]) -> Report:
    return Report(
        app_id=ref.app_id, findings=findings, summary=summarize(findings), state=None, can_apply=False,
        steam_running=machine.steam_running, log_path="", paths=(None, None), native=ref.native,
        source="lutris", settings_readable=False, settings_reason=reason,
    )


def _collect_lutris(ref: GameRef, machine: Machine) -> Report:
    game = ref.lutris or machine.lutris_game(ref.app_id)
    if game is None:
        finding = Finding("lutris-game-unknown", "context", "Could not find this game in Lutris",
                          "Lutris's list of installed games does not hold it any more, so it was not checked.",
                          "", "", "", "check", ())
        return _lutris_unknown(ref, machine, "Lutris no longer lists this game", [finding])
    facts = Facts(
        app_id=ref.app_id, steam_app=False, native=game.is_native, launch_options="",
        launch_options_readable=False, compat_tool="", proton_family="", proton_major=None,
        gpu_vendors=machine.gpu_vendors, session=machine.session, log_lines=None, log_modified="",
        launcher="lutris",
    )
    if not lutris_check.covered(game.runner):
        # Only what check_lutris says about it: Diagnose does not look further.
        rows = _quiet(lambda: lutris_check.check_lutris(game=game, config=None, tool_exists=machine.tool_exists), [])
        findings = diagnose(facts, rules=[], launch_findings=rows, checks=[])
        reason = f"Diagnose does not cover {game.runner} games" if game.runner else \
            "Diagnose does not cover games without a runner"
        return _lutris_unknown(ref, machine, reason, findings)

    config = _quiet(lambda: lutris_config.merged_config(game), None)
    dirs = list(machine.lutris_proton_dirs) if machine.lutris_proton_dirs is not None else None
    rows = _quiet(lambda: lutris_check.check_lutris(
        game=game, config=config, tool_exists=machine.tool_exists, proton_dirs=dirs,
    ), [])
    rows = _sandbox_rows(rows, _lutris_blind(game, config, machine), machine)
    install = _path(ref.install_path) or game.install_path or (Path(game.directory).expanduser()
                                                               if game.directory else None)
    prefix = _path(ref.prefix_path) or game.prefix_path
    checks = [*_machine_rows(machine, game.is_flatpak, "Lutris"), *_game_rows(install, prefix)]
    findings = diagnose(facts, rules=[], launch_findings=rows, checks=checks)
    return Report(
        app_id=ref.app_id,
        findings=findings,
        summary=summarize(findings),
        state=None,
        can_apply=False,  # ProtonShift never writes a Lutris game's settings
        steam_running=machine.steam_running,
        log_path="",
        paths=(None, None),
        native=game.is_native,
        source="lutris",
        settings_readable=config is not None,
        settings_reason="" if config is not None else "Lutris's settings for this game could not be read",
    )


def collect_game(ref: GameRef, machine: Machine | None = None) -> Report:
    """Diagnose one game of any launcher. Reads only; never raises for missing data.

    ``machine`` is what :func:`gather_machine` read; a fresh one is gathered
    when none is given. With one, checking the game starts no process and
    parses no Steam VDF file.
    """
    if machine is None:
        machine = gather_machine()
    if ref.source in ("steam", "shortcut"):
        return _collect_steam(ref, machine)
    if ref.source == "heroic":
        return _collect_heroic(ref, machine)
    if ref.source == "lutris":
        return _collect_lutris(ref, machine)
    finding = Finding("source-unknown", "context", "Diagnose does not know this kind of game",
                      f"The game comes from {ref.source or 'an unknown launcher'}, which Diagnose does not check.",
                      "", "", "", "check", ())
    return Report(
        app_id=ref.app_id, findings=[finding], summary=summarize([finding]), state=None, can_apply=False,
        steam_running=machine.steam_running, log_path="", paths=(None, None), source=ref.source,
        settings_readable=False, settings_reason=f"Diagnose does not cover {ref.source or 'these'} games",
    )


def collect(
    app_id: str,
    *,
    install_path: str,
    prefix_path: str,
    shortcut_options: str | None,
    native: bool,
    protondb_tier: str,
) -> Report:
    """Gather everything about one Steam game or shortcut and diagnose it. Reads only; never raises for missing data.

    ``shortcut_options`` not None means a Non-Steam shortcut whose launch
    options are given (Steam keeps them in the shortcut, not in localconfig).
    The same as :func:`collect_game` with a fresh :class:`Machine`.
    """
    ref = GameRef(
        source="steam" if shortcut_options is None else "shortcut",
        app_id=app_id,
        install_path=install_path,
        prefix_path=prefix_path,
        native=native,
        shortcut_options=shortcut_options,
        protondb_tier=protondb_tier,
    )
    return collect_game(ref)
