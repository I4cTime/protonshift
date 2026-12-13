# Security Policy

## Supported versions

Only the `1.x` line (the native Qt Quick / PySide6 rewrite) is supported.
Releases before `1.0.0` predate the rewrite and will not receive security
fixes.

## Reporting a vulnerability

**Do not open a public issue.** Report privately via [GitHub Security
Advisories](https://github.com/I4cTime/protonshift/security/advisories/new).
This is the same flow linked from the issue template and the security
contact link on this repo.

Include what ProtonShift version (or commit hash) you're on, your
distribution, and reproduction steps.

## Response expectations

ProtonShift is a single-maintainer, unfunded project. Reports are handled
best-effort - there's no SLA. You should get an acknowledgment and, if the
report is valid, a fix or mitigation timeline.

## Scope

ProtonShift is a native desktop app: no HTTP server, no Electron, and nothing
listens on the network. It makes outgoing HTTPS requests only for the GE-Proton
release list and downloads, ProtonDB ratings, the manual update check and the
fix pack download below. The security-relevant code paths are:

- **Filesystem writes to game/tool config** (`MangoHud.conf`, `scb.conf`,
  Heroic per-game JSON, Steam launch options, save backups, your own fixes,
  and the snapshots Diagnose saves before a fix) - path and filename
  handling for these goes through
  `protonshift/core/paths.py`, which rejects `..`/absolute/null-byte escapes
  and constrains writes to expected roots. A bypass here that lets untrusted
  input write or delete outside those roots is a security issue.
- **Host command execution.** Inside the Flatpak sandbox, `core/host.py`
  routes host tool calls (`nvidia-smi`, `gamescope`, `protontricks`,
  `xrandr`, etc.) through `flatpak-spawn --host`. Anything that lets
  untrusted input reach these calls unsanitized - including `scb.conf`,
  which is bash-sourced at game launch - is a security issue.
- **The fix pack download.** If the user allows it (asked once, off until
  answered) or presses "Check now", `core/fix_pack_updates.py` downloads one
  file over HTTPS from a fixed address on GitHub, the `fix-pack` branch of
  this repository, with no redirect followed and a 2 MB limit. The file is
  data, never executed: it goes through the same loader and limits as the
  pack that ships with the app (`core/fix_pack.py`, contract in
  [docs/fix-pack.md](docs/fix-pack.md)), is used only when its revision is
  higher than the pack in use, and nothing it proposes is applied without
  the user's click. It carries the same trust as an app release, because
  whoever can write to this repository could ship either. A pack that gets
  past the loader's limits to put free text into launch options, or a way
  to make the app take a pack from another address, is a security issue.

Bugs outside this scope (a game misbehaving, a UI glitch) are regular bug
reports - use the [bug report template](.github/ISSUE_TEMPLATE/bug_report.yml)
instead.
