<p align="center">
  <img src="assets/brand/mark.svg" alt="ProtonShift" width="120">
</p>

<h1 align="center">ProtonShift</h1>

<p align="center">
  <b>Your game won't start. Find out why.</b><br>
  One ranked list of what is wrong with a Steam, Heroic or Lutris game, from its settings, its last log and this PC.<br>
  Steam and Heroic fixes you preview first and can undo. Gamescope, MangoHud and the rest of the tuning, in the same app.
</p>

<p align="center">
  <a href="https://github.com/I4cTime/protonshift/actions/workflows/ci.yml"><img src="https://github.com/I4cTime/protonshift/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/I4cTime/protonshift/releases/latest"><img src="https://img.shields.io/github/v/release/I4cTime/protonshift?label=release&color=8b5cf6" alt="Latest release"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-AGPL--3.0-blue" alt="License: AGPL-3.0"></a>
  <img src="https://img.shields.io/badge/platform-Linux-FCC624?logo=linux&logoColor=black" alt="Platform: Linux">
  <a href="https://protonshift.i4c.studio"><img src="https://img.shields.io/badge/website-protonshift.i4c.studio-8b5cf6" alt="Website"></a>
  <a href="https://discord.gg/5uEApw5uEz"><img src="https://img.shields.io/badge/discord-join%20the%20studio-5865F2?logo=discord&logoColor=white" alt="Discord"></a>
  <a href="https://x.com/i4c_studio"><img src="https://img.shields.io/badge/follow-%40i4c__studio-000000?logo=x&logoColor=white" alt="X (Twitter)"></a>
</p>

<p align="center">
  <a href="#why-protonshift">Why</a> &middot;
  <a href="#install">Install</a> &middot;
  <a href="#features">Features</a> &middot;
  <a href="ARCHITECTURE.md">Architecture</a> &middot;
  <a href="#development">Development</a> &middot;
  <a href="#license">License</a> &middot;
  <a href="https://protonshift.i4c.studio">Website</a>
</p>

---

## Why ProtonShift?

The game does not start. Or it starts and closes a second later. The
launcher shows nothing useful, and the reason is in a log file or a setting
you did not know to look at.

ProtonShift is the app you open then. Press **Diagnose** on the game and you
get one list, most serious first, built from the game's settings, its last
log, this PC (Vulkan drivers, free disk space) and a pack of checked rules.
Every finding shows the log line or setting it comes from.

For Steam and Heroic games, **Fix this** shows each setting it will change,
before and after, saves a snapshot, and applies the change when you click.
**Undo** puts it back. A Non-Steam shortcut gets the new launch options to
copy instead, and a Lutris game gets instructions, because ProtonShift never
writes to Lutris. Nothing is applied without a preview and a click.

You do not have to open every game to find the broken ones: the library
checks them in the background and marks the ones that need attention.

The tuning tools are in the same app: Proton builds, gamescope, MangoHud,
ScopeBuddy, environment variables and profiles. It is a native desktop app,
**Qt Quick (QML)** driven from **Python via PySide6**, with no Electron, no
bundled browser and no backend server to run or secure.

## Install

The recommended path is the signed [I4C Flatpak repository](https://flatpak.i4c.studio) -
add it once and updates arrive with `flatpak update`:

```bash
flatpak remote-add --user --if-not-exists i4c https://flatpak.i4c.studio/index.flatpakrepo
flatpak install i4c io.github.i4ctime.protonshift
flatpak run io.github.i4ctime.protonshift
```

Alternatively, tagged GitHub releases attach a prebuilt `.flatpak` bundle
(one-shot install, no auto-updates) - see
[Releases](https://github.com/I4cTime/protonshift/releases) - or build
locally from the manifest; full variants and options are in
[flatpak/README.md](flatpak/README.md).

## Features

Fixing comes first and tuning second, the same order as the app's own
navigation: **Fix** (the Library, with Diagnose), **Tune** (Proton builds,
Gamescope, Environment, MangoHud, ScopeBuddy) and **This PC** (Displays,
Controllers, System).

### Diagnose

One button per game that lists what is wrong with it, most serious first:
"Stops the game from starting", "Probably the cause", "Worth trying", "For
context" and "Checked and fine". It works for Steam games, Non-Steam
shortcuts, Heroic games and Lutris games, and looks at:

- the game's own settings as its launcher would use them (launch options,
  Proton or Wine build, install folder, prefix, wrappers)
- the game's last log (the Proton log for Steam, Heroic's launch log when
  "verbose logs" is on); with no Proton log, Diagnose offers to turn logging on
- this PC (a working Vulkan driver, a 32-bit Vulkan driver, free disk space)
- a bundled pack of 26 rules, each linked to where its knowledge comes from

Every finding shows the log line or setting behind it, and a check that could
not run says so instead of calling the game fine. Diagnose reads files and
settings only and never starts the game.

"Fix this" shows each setting the fix changes, before and after, saves a
snapshot, then applies the change in one click. Undo puts it back, also after
a restart, and asks before overwriting anything changed since. Diagnose warns
when Steam or Heroic is open, because either can overwrite the change.

Fixes apply to Steam and Heroic games. For a Non-Steam shortcut Diagnose gives
you the new launch options to copy instead of writing them, and for a Lutris
game each finding says what to change in Lutris: ProtonShift never writes to
Lutris, and Lutris keeps no log of a game's last run. Your own fixes under
`~/.config/protonshift/fixes/` still load, and show for Steam games under
"Worth trying", marked "yours". The rule format is in
[docs/fix-pack.md](docs/fix-pack.md).

New rules can arrive without an app update. The first time Diagnose opens it
asks once whether to get new fixes automatically; after a yes ProtonShift
checks GitHub at most once a day, otherwise only when you press "Check now"
in Settings, Fixes. A check downloads one file and sends nothing about your
games or PC, and a downloaded pack is held to the same limits as the
built-in one ("Back to the built-in fixes" drops it).

### Library health

After the library loads, every game is checked in the background, from its
settings and logs only. A game that will not start gets a red mark, one that
is worth a look an amber mark, and the Library tab shows how many need
attention; the "Needs attention" filter lists only those. A game whose check
could not run says why instead of being called fine. A problem with this PC,
such as no working Vulkan driver, is shown once above the list and in the
System page's "Game readiness" card, not on every game.

### Your entire library, unified

Pulls games from **Steam** (including Non-Steam shortcuts you added by hand),
**Heroic** (Epic, GOG, Amazon and sideloaded games) and **Lutris** into one
searchable list, with per-source counts and one-click launch, install-folder,
and Wine-prefix access. The game pane starts with the game's status and
Diagnose; the settings below it sit under "Tune this game". Native Linux games
are marked as such, and Steam's own tools (Proton builds, runtimes) are kept
out of the list.

### Launch options, with quick presets

Edit per-game launch options directly, or toggle common snippets without
memorizing them: GameMode, force-NVIDIA-dGPU offload, MangoHud, Proton debug
logging, and a ScopeBuddy wrapper. Each preset greys out with an install hint
if the underlying tool isn't found. Snippets are placed around `%command%`
for you, so a preset never ends up as a stray game argument, and switching
games with unsaved edits asks before dropping them.

### Proton log viewer

Turn on Proton's debug log for a game and read it in the app: the end of
`steam-<appid>.log`, with a filter for lines that look like problems, plus
copy and open-file. Large logs are never loaded whole.

### Compatibility tool selection

Pick a Proton or Wine build from a dropdown - Steam's `compatibilitytools.d`
and built-in tools, or Heroic's `tools/wine` and `tools/proton` - instead of
hunting through config files. Valve's builds are listed under the names Steam
uses, including Proton 10, Proton 11 and Proton Hotfix, and a game still set
to an old name gets a one-click fix in Diagnose.

### GE-Proton manager

The Proton builds page lists the custom builds in Steam's `compatibilitytools.d`
(size, version, which games pin them), shows the latest
[GE-Proton](https://github.com/GloriousEggroll/proton-ge-custom) releases,
and installs them with sha512 verification and a cancellable progress bar -
or removes them, warning when a game still uses the build. New builds show
up in the per-game Proton picker immediately. Builds installed system-wide by
your distro (`/usr/share/steam/compatibilitytools.d`) are listed as well.

### ProtonDB rating per game

The game detail pane shows the community [ProtonDB](https://www.protondb.com)
tier (Platinum → Borked), report count, confidence and trending tier, with a
link to the full page. Lookups send only the Steam App ID, are cached for a
day, and can be switched off under Settings, Privacy.

### Heroic per-game toggles

Esync/Fsync, DXVK/VKD3D auto-install, MangoHud, GameMode, and NVIDIA Prime
offload for Heroic games, saved straight to Heroic's per-game config. A
switch the game leaves to Heroic shows Heroic's own default.

### Gamescope command builder

Build a full `gamescope` invocation visually: output/game resolution with
quick presets, FPS limit, FSR upscaling with sharpness, integer scaling, HDR,
and window mode, plus a free-text field for extra arguments - with a live
command preview to add to the selected game's launch options or copy. Can also emit a
ScopeBuddy override (`SCB_AUTO_*` env vars + `scb --`) instead of a raw
command.

### ScopeBuddy integration

A dedicated editor for [ScopeBuddy](https://github.com/HikariKnight/ScopeBuddy)'s
`scb.conf` - global config and per-app overrides under `scb.conf.d/`, plus
reusable environment-variable snippets. Comments and existing bash structure
in the file are preserved on write.

### MangoHud config editor

Visual editing for global (`~/.config/MangoHud/MangoHud.conf`) and per-game
(`wine-<game>.conf`) configs - metrics grouped by category, overlay position,
toggle hotkey, and log folder, with presets to get started fast.

### Environment variables, wherever your desktop reads them

Manage system-wide gaming environment variables with presets for common
GPU/Proton/Wayland tuning, and choose where they go:
`~/.config/environment.d/70-protonshift.conf` (systemd user sessions - GNOME,
KDE Plasma, sway/Hyprland under uwsm), `~/.profile` (login shells and
display-manager session wrappers) or `~/.xsessionrc` (Debian/Ubuntu/Mint X11
sessions). ProtonShift detects how your session was started, recommends the
target it actually reads, and warns with a one-click switch when the selected
one isn't it. Shell files get a clearly marked managed block; everything
outside it is left untouched. "Copy as Steam launch options" turns the same
variables into a `KEY=value … %command%` prefix for a single game.

### Wine/Proton prefixes, shader cache, and save backups

Per-game prefix size and detected DXVK/VKD3D-Proton versions with one-click
delete; per-game shader cache size with clear; and save-file backup/restore
via timestamped ZIPs.

### Configuration profiles

Save a game's launch options, compatibility tool, environment variables, and
power profile as a named profile, then reapply it later - to the same game or
a different one. Export all profiles (or one) to a JSON bundle and import it
on another machine; imports are validated entry by entry and never overwrite
an existing profile unless you ask.

### Protontricks

Run Protontricks without leaving the app - open its GUI for a game, or
quick-run common verbs. Supports native and Flatpak Protontricks installs.

### System info & display management

GPU detection, read when the app starts and on Refresh (NVIDIA via
`nvidia-smi` with name, driver, VRAM and temperature; AMD/Intel via sysfs
with the kernel driver and temperature), power-profile switching (`system76-power`, `power-profiles-daemon`), and
per-monitor resolution/refresh-rate control over `xrandr`, `hyprctl`,
`wlr-randr`, or `kscreen-doctor`, depending on your session. A mode change
asks "keep it?" and goes back on its own after 15 seconds if you don't. The
"Game readiness" card checks for a working Vulkan driver and a 32-bit Vulkan
driver, and says what to do when one fails.

### Controllers, with a live gamepad tester

Detects connected controllers, generates an `SDL_GAMECONTROLLERCONFIG`
mapping string, and includes a live tester - every button and axis in real
time, plus a rumble test to confirm haptics before you launch a game.

### Appearance, sounds and about

Settings → Appearance: pick a visual style - **Proton Neon** (ambient glow,
gradient buttons), **Phosphor Console** (near-black, hairline borders),
**Soft Glass** (calm, rounded) or **Deepslate** (flat, tight radius) - a
dark/light/system mode, and an accent color from eight presets or any hex
value. Every style ships with a default accent; the override applies on top.
Settings → Sounds adds optional interface sounds (three sets, a volume, and
success/error chimes for saves and installs), and Settings → About shows the
version, a manual update check, and where the app keeps its files.
See [ARCHITECTURE.md](ARCHITECTURE.md) for how the design-system tokens work.

## Know a fix?

If you found what makes a game start or run on Linux, Diagnose can learn it.
[Report a fix](https://github.com/I4cTime/protonshift/issues/new?template=fix_report.yml)
with the log line and what fixed it; it does not need to be a finished rule.
To write the rule yourself, [docs/adding-a-fix.md](docs/adding-a-fix.md) walks
through it.

## Development

```bash
./run.sh
```

First run creates a `.venv`, installs the app in editable mode (PySide6 +
`vdf`), and launches. Re-run any time - it re-syncs dependencies and is
near-instant once the venv is current. Or manually:

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
python -m protonshift
```

```bash
ruff check protonshift
pytest
```

CI (`.github/workflows/ci.yml`) runs the same `ruff check` and `pytest`, plus
`pyside6-qmllint` over `protonshift/qml`, on Python 3.11 and 3.12.

See [ARCHITECTURE.md](ARCHITECTURE.md) for the project layout, the
PySide6/QML threading pattern, and the release process, and
[CLAUDE.md](CLAUDE.md) for contributor/agent conventions.

## License

[AGPL-3.0](LICENSE) - copyleft for the network era. If you ship a modified
version of ProtonShift (even as a hosted service), the source has to stay
open.
