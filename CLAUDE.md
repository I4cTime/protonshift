# CLAUDE.md

ProtonShift - native Qt Quick (QML) desktop app for managing Linux game
configuration (Steam/Heroic/Lutris, gamescope, MangoHud, ScopeBuddy, gamepads).
See README.md for what it does, ARCHITECTURE.md for how it's built. This file
is conventions and constraints only.

## Stack

- **Python + PySide6 + QML.** There is no Node/JS toolchain in this repo -
  no `package.json`, no pnpm/npm, no bundler. Don't add one or suggest one.
- Packaging is `pyproject.toml` (setuptools). Runtime deps: `PySide6`, `vdf`.
  Dev deps (`pip install -e ".[dev]"`): `ruff`, `pytest`.

## Commands

- `./run.sh` - dev entrypoint. Builds `.venv` on first run, re-syncs deps on
  every run (fast once current), launches the app. Use this, not a bare
  `python -m protonshift`, unless you already have an active venv.
- `ruff check protonshift` - lint. Matches CI.
- `pytest` - test suite (`tests/`). Qt-free by design; runs without a
  display. Matches CI.
- `pyside6-qmllint -I protonshift/qml protonshift/qml/**/*.qml` - QML lint.
  Matches CI (`.github/workflows/ci.yml`).

## Project layout

- `protonshift/core/` - pure-Python domain logic. No PySide6 import here,
  ever - this is what keeps `tests/` Qt-free and fast. Anything that
  touches disk or a subprocess belongs here, not in a controller.
- `protonshift/controllers/` - QObject bridges (`Property`/`Signal`/`Slot`)
  exposing `core/` to QML. Blocking work must run via
  `controllers/_worker.py`'s `start_worker()` on a background thread and
  report back through a queued signal - never call `core/` disk/subprocess
  functions directly from a `Slot` on the GUI thread.
- `protonshift/qml/App/` - the design system (`Theme.qml` singleton + `Ps*`
  components). Read colors from `Theme`, don't hardcode them in a page.
- `flatpak/` - two manifests, not one:
  - `flatpak/io.github.i4ctime.protonshift.yml` - local build, network +
    pip. Use this for a quick local Flatpak build or when testing packaging
    changes day to day.
  - `flatpak/flathub/` - offline Flathub-compliant manifest. No build-time
    network; PySide6 comes from `io.qt.PySide.BaseApp`, not pip. Only touch
    this when working on the actual Flathub submission - it has different
    constraints from the local manifest and the two must not be conflated.

## Security - don't relax without understanding why

- `core/shader_cache.py`'s `app_id` validation (`_APP_ID_RE`, decimal digits
  only, plus `validate_within` containment) closes a path-traversal bug: app
  ids are read from `appmanifest_*.acf` filenames on disk, which aren't
  trusted input, and an id like `..` would make cache deletion `rmtree` the
  wrong directory.
- `core/scopebuddy.py`'s `_KEY_RE` (`^[A-Za-z_][A-Za-z0-9_]*$`) is
  load-bearing: `scb.conf` is bash-sourced at every game launch, so an
  unvalidated key would be persistent command injection into that shell.
  `write_scb_conf` raises before writing a byte if any key fails this
  check. Keep it that way.
- `core/fix_pack.py`'s action limits (`_KEY_RE`, `_ENV_VALUE_RE`,
  `_GAME_ARG_RE`, `_WORD_RE`, the forbidden-variable list) are load-bearing:
  Diagnose writes a rule's actions into Steam launch options (and Heroic's
  per-game settings), and Steam hands those to a shell at every launch, so a looser pattern is command injection
  by data file. A pack may only set variables from a short list of name
  families; the user's own fixes may set any variable, and `core/fix_apply`
  writes their values single-quoted and refuses what quoting cannot make
  safe. `docs/fix-pack.md` is the contract for the format; change it first,
  in its own commit, then the code.
- `core/snapshots.py`'s `app_id` check (decimal digits only, plus
  `validate_within`) is the same kind of boundary as the shader cache's: the
  id becomes a file name. Entries holding a newline or NUL are dropped on
  read as well as refused on write, because Undo writes them into Steam's
  config.
- `core/heroic_config.py`'s `write_launch_state` checks every value before
  writing a byte: environment names must match `^[A-Za-z_][A-Za-z0-9_]*$`
  and appear once, and no text may hold a control character or line break.
  Heroic starts games without a shell, but a variable or a wrapper still
  decides what runs. Diagnose's Heroic fixes write only through it.
- The Heroic snapshot store's id check in `core/snapshots.py`
  (`_HEROIC_ID_RE`, `[A-Za-z0-9][A-Za-z0-9._-]{0,127}`, plus
  `validate_within`) is the same kind of boundary as the Steam one: the id
  becomes a file name under `snapshots/heroic/`. Don't loosen it to fit an
  id; an id that fails gets Copy only, no Apply.
- The fix pack download is the app's one way for rules to arrive from the
  network, so every part of `core/fix_pack_updates.py` is load-bearing. It
  fetches only the constant `PACK_URL` (no setting, file or environment
  variable may change it, or anyone who can write one picks the rules),
  follows no redirect (the answer comes from that address or not at all),
  caps the body at `fix_pack.MAX_PACK_BYTES` (2 MB; a larger answer is
  refused, never cut short and used), takes only a revision higher than the
  pack in use (so an old pack cannot be replayed to bring back a withdrawn
  rule), and runs the stored file through
  `fix_pack.load_pack` again at every load (a copy changed on disk is
  checked like a fresh download). The number N in a revision
  is one to four digits, so no revision can overflow `int()`, and `check()`
  never raises: any surprise ends as a recorded "failed". "Back to the
  built-in fixes" records the revision it left in `state.json`; the daily
  check does not take that revision again, only a higher one, and "Check
  now" takes any revision higher than the pack in use. In `core/fix_pack.py`, `SOURCE_HOSTS` and
  `_WEB_ADDRESS_RE` (no web address in a title, cause or `manual` text) hold
  for every pack: a rule's link is opened in the user's browser, and now
  that a pack can come from the network, that link must stay on the sites
  rules are drawn from. Pack text may not hold an invisible
  format character (Unicode category `Cf`), and the web address check reads it
  after NFKC normalization, so full-width letters do not slip past; the user's
  own fixes are not held to this. Tests: `tests/test_core_safety.py` and
  `tests/test_fix_pack_updates.py`.
- If you touch any of these, add/update the corresponding case in
  `tests/test_core_safety.py` (`tests/test_snapshots.py` for the snapshot
  store) in the same change.

## Conventions

- Controllers expose GUI-safe types only (`QVariantList`, `QVariantMap`,
  `str`/`bool`/`int`) - don't leak `core/` dataclasses into QML.
- New controllers follow the pattern in `controllers/games_controller.py`:
  public `Slot` sets a loading flag and calls `start_worker`; a private
  result signal updates state and clears loading on the GUI thread; a
  private error signal clears loading on failure so an exception can't wedge
  the UI in a loading state.
- Appearance = a visual *style* (neutrals + shape) × dark/light × an accent
  color. Styles live in two places that must agree: the registry in
  `core/appearance.py` (`STYLES`, defaults, migration) and the `styles`
  table in `qml/App/Theme.qml` (dark + light neutral palettes with identical
  keys). Every color-family token (primary/glow/gradients/onPrimary) is
  derived from the accent in `Theme.qml` - never add a per-style copy of
  them. `tests/test_theme_parity.py` checks the two registries agree.
