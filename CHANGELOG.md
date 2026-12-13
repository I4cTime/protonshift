# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [1.4.0] - 2026-12-13

### Added
- **Diagnose** (Library). One list of what is wrong with a game, ranked as
  "Stops the game from starting", "Probably the cause", "Worth trying", "For
  context" and "Checked and fine", for Steam games, Non-Steam shortcuts,
  Heroic games and Lutris games. For a Steam game or shortcut it looks at
  the launch options, the Proton build, the install folder and the end of
  the Proton log. For a Heroic game it looks at the game's Heroic settings
  (the install folder, the Wine or Proton build, wrappers, and GameMode or
  MangoHud switched on in Heroic while not installed, which stops Heroic
  from starting the game) and at the game's last launch log, which Heroic
  only keeps when "verbose logs" is on; Diagnose says so when it is off. For
  a Lutris game it looks at the program, folder, Wine build, prefix and
  command prefix as Lutris would use them, with the game's, the runner's and
  the system settings merged. Every game also gets this PC's checks: a
  working Vulkan driver, a 32-bit Vulkan driver, and free space on the drives
  holding the game and its prefix. Steam and Heroic games are matched against
  a pack of 26 rules that ships with the app: 18 recognise a line in the
  game's log, 6 look at its launch settings, and 2 are tweaks for one game.
  20 of the rules cover Heroic games too, and their instructions give the
  Steam and the Heroic way. Each finding shows the log line or the setting
  it is based on, and a rule from the pack links to where its knowledge comes
  from. A check that could not run says so instead of reporting the PC as
  fine. With no Proton log, Diagnose offers to turn logging on. It reads
  files and settings only and never starts the game.
- **Fix this, and Undo**, for Steam and Heroic games. "Fix this" shows each
  setting the fix changes, before and after, then applies the change in one
  click. For a Steam game that is the launch options or the Proton build; for
  a Heroic game the environment variables, wrappers, launcher arguments or
  the game's own Wine or Proton build, in the fields Heroic reads. Only the
  settings a fix changes are written. A snapshot is saved first, and if that
  fails nothing is written. Undo puts back the last fix, also after
  restarting the app, and asks before overwriting changes made since.
  Diagnose warns when Steam is running, because Steam rewrites its settings
  when it closes and a fix applied now can be lost, when Heroic is open,
  because Heroic can overwrite the change, and when the launch options editor
  has unsaved changes.
- For a Non-Steam shortcut Diagnose shows the findings and a "Copy new launch
  options" button but cannot apply a fix, because ProtonShift cannot write
  Steam's shortcuts file. ProtonShift never writes to Lutris: each finding
  for a Lutris game says what to change in Lutris. Lutris keeps no log of a
  game's last run, so Lutris games get no log findings, and a Lutris game run
  by something other than Wine or native Linux (an emulator, for example) is
  reported as not covered, never as fine.
- **New fixes without an app update.** The first time Diagnose opens it
  asks once: "Get new fixes automatically?". Until you answer, and after a
  No, ProtonShift only looks for new fixes when you press "Check now" in
  Settings; after a Yes it looks at most once a day. A check downloads one
  file from the ProtonShift repository on GitHub and sends the app's name
  and version, nothing about your games or PC. A downloaded pack is held to
  every limit the built-in one is, is used only when it is newer than the
  pack in use, and each finding that comes from one of its rules is tagged
  with the pack's revision. The new Fixes card in Settings shows which pack is in
  use and its revision, the switch, "Check now", the result of the last
  check, and "Back to the built-in fixes", which deletes the downloaded
  pack; the daily check then leaves that revision alone and takes only a
  newer one, while "Check now" takes it again.
- **Contributing a fix.** A "Report a fix" issue form, a guide in
  [docs/adding-a-fix.md](docs/adding-a-fix.md), and a check command,
  `python -m protonshift.core.fix_pack_check`. CI fails a change to the pack
  that does not raise its revision.
- **Library health.** After the library loads, every game is checked in the
  background, from its settings and logs only; nothing is started. A game
  that will not start gets a red mark, one that is worth a look an amber
  mark, and the Library tab shows how many games need attention. A "Needs
  attention" filter, with the same count, shows only those games. A game is
  never called fine on a check that could not run: it says why it was not
  checked. A problem with this PC, such as no working Vulkan driver, is shown
  once above the list, with a link to the System page, not on every game.
  After a fix is applied, a game whose only problem came from its old log
  shows "Not run since the last fix" until it has run again.
- **Game readiness** on the System page: this PC's checks for games (a
  working Vulkan driver, a 32-bit Vulkan driver), with what to do when one
  fails.

### Changed
- The game pane starts with the game's status and the "Diagnose" button, for
  every game; the settings below it sit under "Tune this game". Diagnose
  replaces the "Launch check" and "Known fixes…" buttons, and every check
  Launch check made is now a finding in Diagnose. "Proton log…" stays, and
  Diagnose has an "Open log" button.
- The navigation groups are now Fix (Library), Tune (Proton builds,
  Gamescope, Environment, MangoHud, ScopeBuddy) and This PC (Displays,
  Controllers, System). Left and Right walk the tabs in the order shown.
- Your own fixes under `~/.config/protonshift/fixes/` still load. They show
  in Diagnose for Steam games under "Worth trying", marked "yours".
- A rule in the pack names the launchers it applies to and can depend on
  whether the game runs on Proton or Wine. The format is in
  [docs/fix-pack.md](docs/fix-pack.md).
- A rule's source link, which opens in your browser, may only point at the
  sites rules are drawn from (GitHub, WineHQ, the freedesktop and SteamOS
  GitLab, Steam's help pages, the Arch wiki and the Bazzite docs), and a
  rule's title, cause and instructions may not contain a web address. This
  holds for the built-in pack and for a downloaded one.

### Removed
- **The 14 built-in known fixes**, because on checking, none was both
  sourced and still correct: several had no source, some used variable
  names Proton does not document or no longer reads, two put a game argument
  in front of `%command%`, and one turned on BattlEye for a game that does
  not use it. Cyberpunk 2077 and Elden Ring get a sourced tweak in the new
  rule pack instead.
- The five switches the old Known fixes dialog listed for every game
  (disable esync, disable fsync, Proton log, WineD3D, NVAPI), because they
  are not fixes for anything Diagnose can detect. Proton logging is still a
  launch-option preset, and Diagnose offers it when there is no log.

### Fixed
- **The Proton version picker used names Steam does not know.** It offered
  Valve's builds as `proton_9_0`, `proton_8_0` and `proton_7_0`, but Steam
  calls them `proton_9`, `proton_8` and `proton_7`. Choosing one wrote a
  build Steam did not recognise, and Launch check called a game on a real
  Valve build "gone". The picker now lists Steam's own names, including
  Proton 10, Proton 11 and Proton Hotfix. A game still set to an old name
  gets a finding in Diagnose with a one-click fix back to Steam's default.
- **Heroic settings shown as off when they were on.** The Heroic settings
  card showed a switch as off when the game had no setting of its own and
  Heroic's global default turned it on. It now shows Heroic's default.
- Native Linux games from GOG in Heroic were labelled as Windows games.
- A Wine build picked in ProtonShift's Heroic card was written without its
  wineserver, so Heroic did not count it as installed and used another build.
  It now writes what Heroic writes, and Diagnose says when a game's build is
  stored without one and asks you to choose it again in Heroic.
- Lutris game settings are found by the file Lutris records for the game;
  the old lookup could pick another game's file. Settings Lutris keeps in
  `~/.config/lutris` are found too.

## [1.3.2] - 2026-10-13

### Fixed
- **Per-game tools stuck loading.** Picking another game while the prefix and
  shader cache were still being sized left the panel loading for good, and
  prefix details never appeared again until a restart. The same thing could
  block Winetricks installs after switching games mid-install.
- **Deleting a prefix only deletes a prefix.** A Heroic or Lutris game whose
  prefix setting points at an ordinary folder (for example `~/Games`) or at
  your home folder no longer has that folder deleted; ProtonShift now only
  deletes a folder that is actually a Wine or Proton prefix.
- **Flatpak: Lutris games were missing** from the library in the Flatpak
  from flatpak.i4c.studio, which had no access to Lutris's library. It now
  gets a read-only view of it.
- **Flatpak: Winetricks installs could stop to ask about updates**, because
  the setting that turns that prompt off didn't reach the host. It does now.
- **Flatpak: ScopeBuddy's GNOME auto resolution/HDR/VRR** was always reported
  unavailable. `gdctl` is now checked on the host.

## [1.3.1] - 2026-10-04

### Fixed
- **Flatpak: system-wide Proton builds were invisible.** A build installed by
  a distro package (for example Arch's `proton-ge-custom-bin` in
  `/usr/share/steam/compatibilitytools.d`) showed up neither on the Proton
  builds page nor in the per-game Proton picker, because the sandbox has its
  own `/usr`. The Flatpak now gets a read-only view of the host's `/usr` and
  looks there. Native installs were not affected.

## [1.3.0] - 2026-10-04

### Added
- **Launch check** (Library, Per-game tools). Lists the usual reasons a game
  won't start and what to do about each: launch options with no `%command%`
  or two of them, wrapper tools that aren't installed, a Proton build that
  was removed, a missing anti-cheat runtime, a missing install folder, and
  ProtonDB's Borked/Bronze rating as context. Works for Steam games and
  Non-Steam shortcuts.
- **Proton log viewer** (Library, Per-game tools). Shows the end of the
  game's `steam-<appid>.log`, can filter to lines that look like problems,
  turns `PROTON_LOG=1` on, and copies or opens the file.
- **More of your library.** Heroic's Amazon and sideloaded games, Steam's
  Non-Steam shortcuts (with their Proton prefix and Proton version), and
  Lutris runner and store details. Native Linux games are marked and no
  longer get prefix controls.
- **Sounds** (Settings). Interface sounds with an on/off switch, volume and
  three sets (Pulse, Glass, Terminal), plus success and error chimes for
  saves, installs and deletes. On by default.
- **About** (Settings). Version and platform, a manual "Check for updates",
  the app's folders with copy and open, and links to the site, changelog,
  issues and source.
- **Gamescope: add to a game.** The builder's command can be added to the
  launch options of the game selected in Library.
- **Displays: keep or go back.** After a mode change a 15 second dialog
  returns to the previous mode unless you keep the new one.
- Keyboard access to chips, remove buttons, preset rows, power profiles,
  Winetricks rows and the game list (Up/Down).

### Changed
- Navigation is grouped (Games, Tools, All games, This PC) and Settings
  moved to the header. "Proton" is now "Proton builds".
- Appearance settings follow the Mode, Style, Accent override order, gain a
  custom color picker, and show a bright accent darker in light mode so it
  stays readable.
- The Library detail has a Launch button by the title, labels that match
  the game's source, and a confirm dialog before a prefix is deleted.
- Proton builds, Steam Linux Runtimes and redistributables are no longer
  listed as games.
- Hyphens replace em dashes in all app text.

### Fixed
- Launch-option presets and known fixes were appended to the line, so on a
  line without `%command%` they became game arguments and did nothing. They
  are now placed around `%command%`, and a gamescope line replaces an
  existing one instead of nesting.
- The gamescope builder's command lacked `%command%`.
- Displays: Apply and Refresh did nothing, and Hyprland with a Lua config
  refused the mode change while reporting success.
- Switching games silently dropped unsaved launch options; it now asks.
- The "Proton Log" preset pointed at the wrong log location.

## [1.2.0] - 2026-09-27

### Added
- **Environment variables that reach every desktop** (#47). The Environment
  page now has a "Where variables go" selector: `~/.config/environment.d`
  (systemd user sessions - GNOME, KDE, sway/Hyprland under uwsm),
  `~/.profile` (login shells and display-manager session wrappers) or
  `~/.xsessionrc` (Debian/Ubuntu/Mint X11 sessions). ProtonShift recommends
  the one your session actually reads and offers a one-click switch when the
  selected target isn't it. Shell files get a clearly marked managed block
  (`export KEY='value'`, POSIX-quoted); everything outside it is preserved
  byte-for-byte. A "Copy as Steam launch options" button turns the same rows
  into a `KEY=value … %command%` prefix for the stubborn cases.
- **Proton page: GE-Proton manager.** Lists the custom builds in Steam's
  `compatibilitytools.d` (size, version, which games pin them), fetches the
  latest GloriousEggroll releases, and installs them with sha512 verification
  and a cancellable progress bar - or removes them, warning when a game still
  uses the build. Installed builds appear in the per-game Proton picker right
  away. System-wide builds from distro packages (Arch's
  `proton-ge-custom-bin`, anything in `/usr/share/steam/compatibilitytools.d`)
  are listed too, tagged "system" and left to the package manager to remove.
  Tools are identified by the internal name in `compatibilitytool.vdf` - the
  key Steam actually uses - so "in use by" counts and the picker match what
  Steam does.
- **ProtonDB rating per game.** The game detail pane shows the community tier
  (Platinum → Borked), report count, confidence and trending tier, with a link
  to the ProtonDB page. Results are cached for a day. Lookups send only the
  Steam App ID to protondb.com and can be switched off in the System page's
  Privacy card (or from the pane itself).
- **Profile export / import.** The profiles dialog can export all profiles or
  a single one to a versioned JSON bundle and import a bundle back, skipping
  same-named profiles unless you flip the overwrite switch. Imports are
  validated entry by entry (types, env var keys, no newline injection) and
  report imported / skipped / invalid counts.

- **Settings page.** Appearance moved out of the header into a Settings tab
  and was rebuilt around *styles* instead of fixed palettes: Proton Neon,
  Phosphor Console, Soft Glass and Deepslate, each with default colors, plus
  a system/dark/light mode and an accent color override (eight presets or any
  hex). Existing theme choices migrate automatically. The page also hosts
  the ProtonDB privacy toggle and an About card.

- **Displays: resolution and refresh-rate dropdowns.** Each output gets a
  Resolution select, a Refresh rate select scoped to that resolution, the
  current mode as a caption, and an Apply button that only enables when the
  choice differs from what's active - no more scanning a wall of mode chips.
  Hyprland sessions get a native backend (`hyprctl monitors` / `hyprctl
  keyword monitor`), so every mode the panel offers is listed even without
  wlr-randr installed - the XWayland fallback only ever showed one.
- Theme: `Theme.inkOn(fill)` picks dark or light text for any colored
  surface from its luminance; primary buttons and the ProtonDB tier badges
  use it, so custom accents stay readable.

### Changed
- Visual pass across every page: destructive actions (delete override /
  profile / snippet, preset apply that replaces a whole config) now confirm
  first; status lines color by a real success flag from each controller
  instead of sniffing message text; the System page's power profile list
  scrolls instead of clipping on short windows.
- Flatpak: the sandbox now has `--share=network` (GE-Proton downloads and
  ProtonDB lookups) and may create `~/.profile` / `~/.xsessionrc` for the
  managed env block. Nothing else talks to the network.
- Docs: release flow and contributing notes describe the main-only branching
  model (`develop` is gone since 1.1.1).

## [1.1.1] - 2026-09-15

### Fixed
- **Environment Variables: warn when environment.d can't reach your session**
  (#47). `~/.config/environment.d` is only read by systemd's user manager, so
  on desktops a display manager starts directly (Cinnamon, XFCE, MATE, a bare
  `startx` session) or on systems without systemd the file is written but
  games never see it - MangoHud/Gamemode silently don't activate. The page
  now probes `graphical-session.target` and shows a warning with the
  alternatives (`~/.xsessionrc` / `~/.profile` exports, or per-game Steam
  launch options) instead of letting "Saved" imply it works. Quoting in the
  written file was never the problem.

### Changed
- Lint: ruff 0.16 (wider default rule set) - dropped ~110 stale `noqa`
  markers for rules that were never enabled, and tidied the handful of real
  findings (explicit `check=False` on `subprocess.run`, no call in argument
  defaults, `contextlib.suppress` for best-effort discovery).
- CI: `github/codeql-action` 4.37.9 (init + analyze bumped together - split
  Dependabot bumps fail with a config-version mismatch), `action-gh-release`
  3.0.3.

## [1.1.0] - 2026-08-04

### Changed

- **New brand**: the app icon (Flatpak icon set + scalable SVG) and in-app
  logo (header + splash) are now the "broken ring" sigil mark - a
  summoning circle with a proton core in the Arcane violet gradient -
  replacing the old chevron tile and matching the refreshed
  [protonshift.i4c.studio](https://protonshift.i4c.studio).

## [1.0.1] - 2026-07-25

### Fixed
- **Environment Variables: the ✕ button now removes the row** (#52). QML's
  `model.removeRow(i)` was resolving to QAbstractItemModel's built-in C++
  convenience instead of the same-named Python slot, landing in the default
  `removeRows()` stub that does nothing. The model now overrides the
  `removeRows()` virtual - the supported hook - so removal works and marks
  the editor dirty.

### Docs
- Dropped the stale-release caveat from the README now that `v1.0.0` is
  published.

## [1.0.0] - 2026-07-22

First stable release: a ground-up rewrite from the Electron prototype to a
native **Qt Quick (QML) + PySide6** desktop app. No Electron, no bundled
browser, no backend server.

### Added
- **Unified game library** - Steam, Heroic (Epic + GOG), and Lutris games in
  one searchable list with per-source counts and one-click launch,
  install-folder, and Wine-prefix access.
- **Launch options** editing with quick presets (GameMode, NVIDIA dGPU
  offload, MangoHud, Proton debug logging, ScopeBuddy wrapper).
- **Compatibility tool selection** - Proton/Wine build picker across Steam's
  `compatibilitytools.d` and Heroic's `tools/wine` and `tools/proton`.
- **Heroic per-game toggles** - Esync/Fsync, DXVK/VKD3D auto-install,
  MangoHud, GameMode, NVIDIA Prime offload.
- **Gamescope command builder** with resolution/FPS/FSR/HDR presets, a live
  command preview, and an alternate ScopeBuddy-override output mode.
- **ScopeBuddy integration** - a dedicated `scb.conf` editor (global + per-app
  overrides) that preserves comments and existing bash structure on write.
- **MangoHud config editor** for global and per-game overlay configs.
- **Environment variable management** persisted to
  `~/.config/environment.d/70-protonshift.conf`.
- **Wine/Proton prefix, shader cache, and save-backup tools** - per-game
  prefix size and DXVK/VKD3D-Proton detection with one-click delete,
  shader-cache size/clear, and timestamped ZIP save backup/restore.
- **Configuration profiles** - save and reapply a game's launch options,
  compatibility tool, environment variables, and power profile.
- **Game-specific fixes database**, matched per App ID or applied
  universally, extensible via `~/.config/protonshift/fixes/`.
- **Protontricks integration** (GUI launch + quick-run common verbs; native
  and Flatpak installs supported).
- **System info & display management** - GPU detection (NVIDIA/AMD/Intel)
  with live temps, power-profile switching, and per-monitor resolution/
  refresh-rate control across X11 and Wayland compositors.
- **Controllers tab** - gamepad detection, `SDL_GAMECONTROLLERCONFIG`
  mapping generation, live button/axis tester, and rumble test.
- **Theming** - six built-in palettes (including a system light/dark
  follower), backed by a token-based design system (`Theme.qml`).
- **Branded startup splash screen.**
- **Flatpak packaging** - a local-build manifest and a Flathub-compliant
  offline manifest in prep for Flathub submission; tagged releases attach a
  prebuilt `.flatpak` bundle.

### Changed
- CI rewritten for the Python/PySide6/Flatpak stack: `ruff check`, `pytest`,
  and `pyside6-qmllint` across Python 3.11 and 3.12, headless
  (`QT_QPA_PLATFORM=offscreen`).
- Tag-triggered release automation (`build-release.yml`) - pushing a `v*` tag
  builds the Flatpak bundle and attaches it to the GitHub release, guarded by
  a version check against `pyproject.toml`.
- Electron packaging trimmed to AppImage-only ahead of the Qt migration, then
  retired once the Qt rewrite landed as the new `main`.

### Fixed
- Host tool calls (`nvidia-smi`, `gamescope`, `protontricks`, `xrandr`, etc.)
  now route through `flatpak-spawn --host` from inside the sandbox.
- Rumble/controller worker-exception handling rewritten to share a common
  guard instead of leaving the UI in an inconsistent state on failure.
- Design-system token and accessibility fixes across QML pages (focus
  states, contrast failures in the light palettes, page-level token
  migration).

### Security
- **Closed a shader-cache path-traversal bug** - `core/shader_cache.py` now
  validates `app_id` (decimal digits only) and containment before any
  `rmtree`, since app IDs are read from on-disk filenames and aren't
  trusted input.
- **Closed a ScopeBuddy config-injection bug** - `core/scopebuddy.py` now
  validates env-var keys (`^[A-Za-z_][A-Za-z0-9_]*$`) before writing
  `scb.conf`, which is bash-sourced at every game launch; an unvalidated key
  was a persistent command-injection vector.
