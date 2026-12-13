# Architecture

ProtonShift is a Qt Quick (QML) desktop app whose UI is backed by Python. There
is no HTTP layer, no bundled browser, and no IPC protocol to version - the
"API" between Python and QML is a set of Qt `QObject`s exposed as context
properties, using ordinary `Property`/`Signal`/`Slot` bindings.

```
protonshift/
  core/            pure-Python domain logic - no Qt imports, no QML awareness
  controllers/     QObject bridges: expose core/ to QML via Property/Signal/Slot
  qml/
    App/           design-system module: Theme.qml + Ps* components
    *.qml          the 8 top-level pages + main.qml (window/nav) + Splash.qml
  app.py           entry point: builds the QML engine, wires controllers in
flatpak/           packaging manifests (see "Packaging" below)
tests/             pytest suite (core-only, no Qt runtime required)
```

## `core/` - domain logic

Everything under `protonshift/core/` is plain Python: file I/O, subprocess
calls, and parsing, with no PySide6 import anywhere in the package. This is
deliberate - it's what makes `tests/` fast and Qt-free, and it's what a
controller threads off the GUI thread (see below).

Roughly one module per integration or feature:

- **Discovery**: `steam.py`, `steam_shortcuts.py` (Non-Steam shortcuts from
  the binary `shortcuts.vdf`), `heroic.py` (Epic, GOG, Amazon, sideloaded),
  `heroic_config.py` (a game's settings over Heroic's global defaults, and
  the only writer of its `GamesConfig/<id>.json`), `lutris.py` - find
  installed games and their config files across native and Flatpak installs
  of each launcher. `lutris_config.py` reads a Lutris game's YAML (game,
  runner and system settings merged) with a small block-style reader, no
  new dependency; what it cannot read with certainty is "could not check".
- **Config editors**: `gamescope.py` (command building), `mangohud.py`,
  `scopebuddy.py`, `env_vars.py`, `vdf_config.py` (Steam launch options),
  `launch_merge.py` (places a snippet around `%command%` instead of
  appending it, plus the single edits a Diagnose fix makes: set or unset a
  variable, add a game argument, remove a wrapper word).
- **System**: `display.py` (xrandr/wlr-randr/kscreen-doctor), `gpu.py`
  (nvidia-smi/sysfs + power profiles), `input_devices.py` (gamepad detection,
  SDL mapping, force-feedback rumble via raw `ioctl`/`struct` packing),
  `host.py` (host command execution, see "Flatpak sandboxing" below).
- **Game maintenance**: `shader_cache.py`, `saves.py` (backup/restore),
  `prefix.py`, `protontricks.py`, `fixes.py` (the user's own fixes),
  `launch_presets.py`, `profiles_storage.py`, `compat_tool.py`,
  `proton_log.py` (tail of `steam-<appid>.log`).
- **Diagnose**: `diagnose.py` (one ranked list of findings; reading is
  `gather_machine` and `collect_game`, the rest is pure), fed by
  `launch_check.py` and `proton_log.py` (Steam games and shortcuts),
  `heroic_check.py` and `heroic_log.py` (a Heroic game's settings and its
  last `launch.log`), `lutris_config.py` and `lutris_check.py` (a Lutris
  game's merged settings), `fix_pack.py` (the loader and its limits, the
  bundled `core/data/fix_pack.json` plus the user's fixes),
  `fix_pack_updates.py` (downloading a newer pack and choosing which pack
  is in use), `fix_pack_check.py` (the command contributors and CI run on a
  pack) and `system_checks.py`;
  `fix_apply.py` plans, applies and undoes a fix, with `snapshots.py`
  keeping what Undo needs. `health.py` turns a report into one state per
  game for the library.
- **The app itself**: `appearance.py` (styles, mode, accent), `sounds.py`
  (sound sets and stored settings), `updates.py` (manual update check).
- **Shared low-level helpers**: `fsutil.py` (atomic writes, dir sizing),
  `paths.py` (path containment / filename sanitization - see
  [CLAUDE.md](CLAUDE.md) for the security note on this), `tool_check.py`
  (`which`-style tool detection), `host.py`.

## `controllers/` - the QML bridge

Each controller is a `QObject` subclass exposed to QML as a context property
in `app.py` (e.g. `GamesController` → `library`, `GamescopeController` →
`gamescope`). A controller's job is narrow: translate QML-friendly
`Property`/`Signal`/`Slot` calls into `core/` function calls, and translate the
results back into QML-friendly types (`QVariantList`, `QVariantMap`, plain
`str`/`bool`/`int`).

### Threading pattern

Anything in `core/` that touches disk or spawns a subprocess is blocking, and
blocking the GUI thread freezes the window. Controllers push that work onto a
worker thread and report back through a **queued** Qt signal, using the shared
helper in `protonshift/controllers/_worker.py`:

```python
start_worker(self._work, on_error=self._workError.emit)
```

`start_worker` runs `target` on a daemon `threading.Thread`. Any exception
raised inside `target` - expected or not - is caught and routed to
`on_error` as a short string, rather than silently killing the thread. Before
this existed, an unexpected exception in a worker body could kill the thread
before its result signal fired, permanently wedging the controller's
`loading`/`busy` flag with no way to recover short of restarting the app.

The typical controller shape (see `controllers/games_controller.py` for a full
example):

1. A public `Slot()` (e.g. `refresh()`) sets `_loading = True`, emits
   `loadingChanged`, and calls `start_worker(self._work, ...)`.
2. `_work()` runs on the worker thread, calls into `core/`, and emits a
   private `Signal` (e.g. `_resultReady`) carrying the result.
3. Because the signal was connected with `QObject.connect` from the GUI
   thread and Qt's default connection type resolves to `QueuedConnection`
   across threads, the connected slot (`_on_result`) runs back on the GUI
   thread - safe to mutate state QML is bound to and to emit
   `*Changed` signals from.
4. A second private signal (`_workError`) is connected to a handler that
   clears `loading` and surfaces the error, so an unhandled exception can't
   leave the UI stuck in a loading state.

`_worker.py` itself is deliberately PySide-free (no Qt import), so its
exception-routing behavior is covered by a plain pytest test with no Qt
runtime involved.

### Diagnose flow

`DiagnoseController` follows the same pattern, with the reading and the
writing kept apart:

1. **Collect on a worker.** `run` builds a `GameRef` from the selected
   library row and calls `diagnose.collect_game`. What every game shares is
   gathered once into a `diagnose.Machine` by `gather_machine`: Steam's two
   config files, the Proton tools and runtimes, the GPU, the session, the fix
   pack and the user's fixes, the Vulkan checks (host commands go through
   `host_run`) and which launchers are running. `collect_game` then reads
   only the game's own files, by source: Steam's config and the Proton log
   tail for a Steam game or a shortcut, the game's Heroic settings and its
   last `launch.log` for a Heroic game, the merged Lutris config for a Lutris
   game. Each becomes a `Facts` for the pure `diagnose()`, which ranks the
   findings. Rules apply only to the launchers they name; Lutris games are
   not matched against the pack. Each run carries a token; a result from an
   older run or another game is dropped.
2. **Plan, pure.** "Fix this" calls `fix_apply.plan_for(actions, state,
   user=...)` on the GUI thread (`user` for the user's own fixes, which may
   set any variable, single-quoted; everything else is held to the pack's
   limits). It reads nothing and returns the before and after state, which
   the dialog shows as rows of only what changes: a `GameState` (launch
   options and compatibility tool) for Steam, a `HeroicState` (environment
   list, wrapper list, launcher arguments, the game's own build) for Heroic.
3. **Snapshot, then write.** Apply plans again on a worker and calls
   `apply_change`, which re-reads Steam's files and refuses if they no longer
   match the plan's `before`, records a snapshot
   (`~/.config/protonshift/snapshots/<appid>.json`, last 20 per game) and
   writes nothing if that fails, then writes `localconfig.vdf` and
   `config.vdf`, putting the first back if the second write fails. The
   snapshot is dropped after a failed write only when the files read back as
   `before`; otherwise it stays for Undo.
4. **Undo.** `undo_latest` writes the latest snapshot's `before` back and
   drops it once the files read back as `before`. If a setting is neither
   that snapshot's `before` nor its `after`, someone changed it since, and it
   refuses unless forced. Snapshots are on disk, so Undo survives a restart.

A Heroic game goes through the second backend, `apply_heroic` and
`undo_latest_heroic`, with the same order and promises. It writes only
through `heroic_config.write_launch_state`, only the parts that differ
between before and after (so a setting the game inherits from Heroic's
defaults stays inherited), and keeps its snapshots in their own store
(`snapshots/heroic/`); Steam's snapshot files are separate.

After a write, `settingsWritten` makes `app.py` refresh the launch options
editor for a Steam game (its text only when the launch options on disk
changed or nothing is unsaved) or the Heroic settings card for a Heroic game,
rescan that game's health, and the diagnosis runs again. Non-Steam shortcuts
get findings but no apply: there is no writer for the binary
`shortcuts.vdf`. Lutris games get findings only; nothing writes a Lutris
file.

### Library health

`HealthController` (`health` in QML) checks the whole library each time it
finishes loading: one `gather_machine`, then `health.scan` runs
`collect_game` and `health.assess` for every game on a worker and hands the
results to QML in batches. A game is checked again after ProtonShift writes
its settings (a Diagnose fix or undo, the launch options editor, the Proton
picker, the Heroic settings card). The states (`attention`, `look`, `ok`,
`unknown`) live in their own map, `statuses`, keyed `source:appId`, not as
a field on the `library.games` rows: changing one row would re-emit the
whole list and re-run the selection handlers. Findings about this PC never
count toward a game; they are `pcChecks`, shown once above the library and
on the System page. A game whose settings could not be read is `unknown`,
never `ok`, and a log finding older than ProtonShift's last fix to the game
does not count.

The fix pack (`core/data/fix_pack.json`) is data, not code. Its actions are
a closed set (set or unset one variable, add one game argument, remove one
wrapper word, use Steam's default Proton, or an instruction for the user),
so no rule can put free text into launch options, which Steam hands to a
shell. The format, the loader's limits and how to add a rule are in
[docs/fix-pack.md](docs/fix-pack.md); `tests/test_fix_pack.py` enforces them
for the bundled pack.

A newer pack can be downloaded (`core/fix_pack_updates.py`, "Distribution"
in docs/fix-pack.md). `FixPackController` (`fixPack` in QML) decides when:
the Diagnose dialog asks once, and the answer is `fixPackUpdates` in
`settings.json` (absent until answered). After a yes, `maybeCheck` runs
shortly after start and each time the Diagnose dialog opens, and checks only
when the last attempt is a day old; Settings' "Check now" always checks. Its
jobs (status, check, back to the built-in pack) run one at a time on a
worker. `packChanged` makes `app.py` scan the library's health again, and an
open Diagnose dialog runs its diagnosis again. While a downloaded pack is in
use, every finding from one of its rules carries a tag naming the revision.

## `qml/` - pages and design system

`qml/App/` is a local QML module (see `qmldir`) providing:

- `Theme.qml` - a singleton holding every design token (colors, spacing,
  fonts) as properties. The look is a visual **style** (`neon`, `console`,
  `soft`, `slate`: neutrals and shape) times a resolved dark/light **mode**
  times an **accent** color, all three bound in from `ThemeController`.
  Every accent-family token is derived from the accent in `Theme.qml`.
  `tests/test_theme_parity.py` checks that the style ids match
  `core/appearance.py` and that each style's dark and light palettes define
  the same token keys.
- `Ps*.qml` components (`PsButton`, `PsCard`, `PsDialog`, `PsSlider`,
  `PsSwitchRow`, `PsSelect`, `PsSectionHeader`, `PsNumberField`, `EnvField`,
  `PsChip`, `PsIconButton`, `PsRowButton`, `GlowBackground`) - the shared component vocabulary every page is built
  from, all reading colors from `Theme` rather than hardcoding them.

`qml/main.qml` is the application window: it hosts the `Binding`s that drive
`Theme` from `themeCtl`, an ambient `GlowBackground`, and the navigation. The
nine pages are grouped by what the user came to do - Fix (`GamesPage`),
Tune (`ProtonPage`, `GamescopeBuilderPage`, `EnvironmentPage`,
`MangoHudPage`, `ScopeBuddyPage`), This PC (`DisplayPage`,
`ControllersPage`, `SystemPage`) - and `SettingsPage` sits in the header.
The shown order is not the page index order, so Left and Right walk
`navOrder`, read off the groups. In `GamesPage` the game pane starts with
the game's health status and the Diagnose button, and the tuning sections
follow under "Tune this game". The shared Ps*
controls play interface sounds through the `sounds` controller; a controller
named like a `Button` property (`display`) must be reached through a page
property inside button handlers, or the button's own property shadows it.
`Splash.qml` is a startup splash shown while the engine loads.

## Flatpak sandboxing

`core/host.py` provides `host_run()`, which prefixes `flatpak-spawn --host`
when running inside a Flatpak sandbox (detected via `/.flatpak-info` or
`FLATPAK_ID`) and is a transparent pass-through otherwise. Every `core/`
module that shells out to a host tool the sandbox doesn't provide -
`nvidia-smi`, `powerprofilesctl`, `gamescope`, `protontricks`, `xrandr`,
etc. - goes through it, so the same code path works identically native or
sandboxed.

## Packaging (`flatpak/`)

Two manifests share one app ID (`io.github.i4ctime.protonshift`):

- **`flatpak/io.github.i4ctime.protonshift.yml`** - local build. Allows
  network at build time and `pip install`s PySide6 and `vdf` directly. Fast
  path to a running package; not Flathub-eligible.
- **`flatpak/flathub/`** - offline Flathub manifest. No build-time network;
  PySide6 comes from `io.qt.PySide.BaseApp` (Flathub's blessed way to ship
  PySide6 without duplicating Qt) rather than being pip-vendored, and only
  the pure-Python `vdf` dependency is vendored (`flatpak/flathub/gen-vendor.sh`
  regenerates it).

See [flatpak/README.md](flatpak/README.md) and
[flatpak/flathub/README.md](flatpak/flathub/README.md) for build commands and
the Flathub submission checklist.

## `tests/`

Pytest suite, all Qt-free by design so it runs without a display or a Qt
runtime:

- `test_core_safety.py` - path-traversal, command-injection, tolerant-decoding,
  and fail-closed-write regressions across `shader_cache`, `scopebuddy`,
  `heroic_config`, `saves`, `vdf_config`, the fix pack's action, source and
  text limits, and the pack download (no redirect, only a higher revision).
- `test_fix_pack.py` and `test_fix_pack_rules.py` - the pack loader against
  [docs/fix-pack.md](docs/fix-pack.md), and a real sample line for every log
  rule plus lines from healthy runs that no rule may match.
- `test_fix_pack_updates.py`, `test_fix_pack_check.py` and
  `test_fix_pack_ui_logic.py` - downloading and choosing a pack, the check
  command, and `FixPackController`'s plain logic and order of work.
- `test_diagnose_sources.py`, `test_heroic_*.py`, `test_lutris_*.py`,
  `test_fix_apply_heroic.py`, `test_snapshots.py` and `test_health.py` -
  Diagnose per launcher, Heroic apply and undo, the snapshot stores and the
  library health states.
- `test_input_devices_structs.py` - pins the 64-bit kernel force-feedback ABI
  (`struct ff_effect` layout, `input_event` size) that `input_devices.py`
  packs by hand.
- `test_theme_parity.py` - cross-checks `Theme.qml`'s palettes against
  `theme_controller.py`'s palette ids, as plain text/regex (no Qt import).

CI (`.github/workflows/ci.yml`) runs `ruff check`, `pyside6-qmllint` over
`protonshift/qml`, and `pytest`, on Python 3.11 and 3.12, with
`QT_QPA_PLATFORM=offscreen` so nothing needs a real display. It also runs
`python -m protonshift.core.fix_pack_check` on the bundled pack, and on a
pull request fails a changed pack whose revision is not higher than the one
on the base branch.

## Release flow

1. Work on a feature branch; CI runs lint + qmllint + tests on every push
   and on PRs into `main` (the only long-lived branch you work on;
   `fix-pack` is written only by the publish workflow below).
2. Open a PR into `main`; merge once checks are green.
3. Tag the merge commit `vX.Y.Z` and publish a GitHub Release from that tag.
4. Publishing the release triggers `.github/workflows/build-release.yml`,
   which builds the Flatpak bundle (via the local, network-enabled manifest -
   the same command documented in [flatpak/README.md](flatpak/README.md)) and
   uploads `io.github.i4ctime.protonshift-<tag>.flatpak` as a release asset.

The fix pack has its own path, separate from app releases: a push to `main`
that changes `protonshift/core/data/fix_pack.json` or the workflow file
itself (or a manual run from `main`) triggers
`.github/workflows/publish-fix-pack.yml`. Two jobs: `test` installs the dev
dependencies and runs the pack tests with a read-only token; `publish`, which
holds the write token, installs nothing and uses nothing from `test`. It runs
the check command with the standard library only, refuses a pack whose
revision is not higher than the published one, and commits the file as
`v<version>/fix_pack.json` to the `fix-pack` branch, where installed apps
download it (see "Distribution" in [docs/fix-pack.md](docs/fix-pack.md)). A
file identical to the published one is not published again. It never
force-pushes.

There is no AppImage, `.deb`, or `.rpm` build anymore - Flatpak is the only
distribution format.
