# Fix pack format (version 2)

The fix pack is the knowledge behind Diagnose: a list of rules, each of which
recognises one situation (a line in the Proton log, a setting, a known game)
and says what it means and what to change. This document is the contract for
that file. `protonshift/core/fix_pack.py` loads and validates it, and
`tests/test_fix_pack.py` fails the build when the bundled pack breaks any rule
written here. Change this document first, then the code.

The bundled pack is `protonshift/core/data/fix_pack.json`. The same file is
published so that an installed app can pick up new rules without an app
update (see "Distribution"). Fixes a user adds for themselves stay in
`~/.config/protonshift/fixes/<appid>.json` in the version 1 shape (see "User
fixes" below).

## Why the format is strict

Steam hands a game's launch options to a shell. A rule that could write any
text into them would be a way to run any command the next time the game
starts. So a rule cannot contain free text that reaches the launch options:
it can only name an environment variable, a value from a narrow character
set, a single game argument, or a wrapper to remove. Everything a rule would
change is shown to the user before it is applied, and a snapshot is saved so
it can be undone.

The same rules apply to the bundled pack as to any pack loaded later from
elsewhere. Nothing here is relaxed because the file ships with the app.

They also apply unchanged to a Heroic game. Heroic does not use a shell: it
passes a game's environment, wrappers and arguments on as a list. A variable
or a wrapper still decides what code runs, so a rule gets no more room there
than it has with Steam.

## File shape

```json
{
  "format": "protonshift-fix-pack",
  "version": 2,
  "revision": "2026.11.1",
  "rules": [ { "...": "one rule, see below" } ]
}
```

- `format` must be exactly `protonshift-fix-pack`.
- `version` is the schema version, an integer. A pack with a higher version
  than the app understands is rejected whole.
- `revision` names this edition of the data: `YYYY.MM.N`, where N is a
  number of one to four digits. Revisions are ordered by their three numbers
  (year, month, N), so `2026.12.2` is newer than `2026.11.9` and older than
  `2026.12.10`. Every change to the pack gets a higher revision.
- `rules` is a list. A rule that fails validation is dropped and reported;
  the other rules still load. (The test suite is stricter than the loader:
  for the bundled pack, any invalid rule fails the build.)

## A rule

```json
{
  "id": "wrapper-gamemoderun-missing",
  "title": "GameMode is in the launch options but is not installed",
  "cause": "Steam runs the game through gamemoderun, which was not found, so the game never starts.",
  "severity": "blocking",
  "match": {
    "app_ids": ["1091500"],
    "log": ["wine: could not load kernel32\\.dll"],
    "when": { "gpu_vendor": ["nvidia"], "session": ["wayland"] }
  },
  "actions": [
    { "type": "env", "key": "PROTON_ENABLE_NVAPI", "value": "1" }
  ],
  "source": "https://github.com/ValveSoftware/Proton/issues/0000",
  "verified": "2026-11-16"
}
```

| field | required | meaning |
|---|---|---|
| `id` | yes | Unique in the pack. Lowercase letters, digits and hyphens, 3 to 64 characters. |
| `title` | yes | What is wrong, in plain words, at most 100 characters. |
| `cause` | yes | One or two sentences a player can follow, at most 400 characters. |
| `severity` | yes | `blocking` (the game will not start), `likely` (probably the reason for the trouble), or `advice` (a known tweak; nothing is wrong). |
| `match` | yes | When the rule applies. See "Matching". |
| `actions` | yes | What to change. May be empty for a rule that only explains. See "Actions". |
| `source` | yes | An `https://` URL where the situation and the remedy can be checked: upstream source code, a public issue, or project documentation. Its host must be on the list below. |
| `verified` | yes | The date (`YYYY-MM-DD`) someone last checked the rule against its source. |

Titles and causes are plain text. They are shown as text, never as markup,
and may not be blank or contain line breaks or other control characters; the
same goes for the text of a `manual` action. None of the three may contain a
web address (`http://`, `https://` or `www.`, in any case): the one link a
rule carries is its `source`. So that the check cannot be stepped around,
none of the three may contain an invisible format character (a zero-width
space, for example), and full-width and other compatibility forms of a
character are read as the plain character.

The host of `source` must be exactly one of `github.com`,
`gitlab.winehq.org`, `bugs.winehq.org`, `gitlab.freedesktop.org`,
`gitlab.steamos.cloud`, `help.steampowered.com`, `wiki.archlinux.org` and
`docs.bazzite.gg`. The link is opened in the user's browser from inside the
app, so a rule may only point at the places rules are drawn from. A URL with
a user name, a password or a port is rejected.

The loader is strict throughout. A key it does not know in a rule, `match`,
`when` or an action rejects that rule, so a typo cannot silently produce a
rule with defaults; an unknown key at the top of the file rejects the whole
pack. A value of the wrong type is rejected, never converted. An empty list
and an empty `when` are rejected. An id may not start with `user-`,
which is kept for the user's own fixes. A file with the same key twice in one
object is rejected whole.

## Matching

`match` holds up to six parts. Every part that is present must hold.
At least one of `app_ids` and `log`, or a `when` that uses `launch_has` or
`env_set`, must be present: a rule that matches every game on every machine
is not a rule. `launchers` on its own does not count.

- `launchers`: a list of `steam` and `heroic`, the launchers whose games the
  rule applies to. Absent means `steam` only, so a rule reaches the games of
  another launcher only after someone has checked that the situation and the
  remedy hold there. Non-Steam shortcuts count as `steam`. Lutris games are
  not matched against the pack at all: Lutris keeps no log of a game's last
  run, and ProtonShift does not change its settings.
- `app_ids`: a list of Steam App IDs (decimal digits only). The rule applies
  to those games. Absent means any game. A rule with `app_ids` may not list
  a launcher other than `steam`: a GOG id can be the same number as a Steam
  App ID and mean another game.
- `log`: a list of regular expressions (Python `re` syntax). The rule matches
  when any one of them is found in any single line of the log tail. Each
  expression must compile, must be at most 300 characters, and must contain
  at least 8 literal characters in a row, so that it is anchored on real text
  and not on a pattern that fits half the log. A repeat (`*`, `+`, `{n}`,
  `{n,m}`, `{n,}`) may only repeat a single character, an escaped character,
  a character class or `.`: `.+`, `\S+` and `[0-9a-f]{7}` are fine, a
  repeated group such as `(a+)+` or `(?:ab|abab)+` is not. An expression may
  hold at most two open-ended repeats (`*`, `+`, `{n,}`). Both limits are
  there because such patterns can take a very long time on a long line. An
  optional group (`(?:...)?`) is allowed; it is not a repeat. Inline flags,
  back-references and conditionals are not allowed. Matching is case
  sensitive, and only the first 2000 characters of a line are looked at.

  What counts toward the 8 literal characters: plain and escaped characters
  (`\.`), also through a group that is not repeated. A character class, `.`,
  an anchor, a lookaround, any repeat and any alternation end the run. What
  is inside a repeat that must match at least once is measured on its own,
  and an alternation is measured as its shortest branch on its own; neither
  joins the text around it. So `kernel(?:32|64)` has 6 in a row and is
  rejected, while `kernel32\.dll` is fine.
  With no log on disk, a rule that has a `log` part does not match.

  The log of a Steam game is its Proton log (`steam-<appid>.log`). The log
  of a Heroic game is that game's `launch.log`, which Heroic only fills
  when its verbose logs setting is on.
- `log_also`: a list of regular expressions under the same limits. Every one
  of them must also be found somewhere in the log tail, each in any line.
  It is only allowed together with `log`. Use it for a line that healthy
  games print too and that means trouble only next to another line: Wine
  reports a missing library for helper processes of games that run fine, so
  the missing-library rule also requires the line that says the game's own
  start failed. The line quoted to the user as evidence is the one `log`
  matched.
- `log_none`: a list of regular expressions under the same limits. None of
  them may be found anywhere in the log tail. It is only allowed together
  with `log`. Use it when a more exact rule covers the same failure, so the
  user gets one finding and not two: DXVK prints "Failed to initialize DXVK"
  after "No adapters found", and the rule for the first leaves the case to
  the rule for the second.
- `when`: conditions on the machine and the game's settings. All listed
  conditions must hold.

| condition | value | holds when |
|---|---|---|
| `gpu_vendor` | list of `nvidia`, `amd`, `intel` | any GPU of a listed vendor is present |
| `session` | list of `wayland`, `x11` | the desktop session is of a listed type |
| `proton_family` | list of `valve`, `ge`, `cachyos`, `other` | the game's Proton build belongs to a listed family |
| `proton_major_min` | integer, 0 or more | the build's major version is at least this |
| `proton_major_max` | integer, not below the minimum | the build's major version is at most this |
| `runner` | list of `proton`, `wine` | the game runs through a build of a listed kind |
| `launch_has` | list of words (same characters as `remove_word`) | every listed word is in the launch options before `%command%`, as a command name (`gamemoderun`) |
| `env_set` | list of variable names | every listed variable is set in the launch options |
| `env_unset` | list of variable names | none of the listed variables is set in the launch options |

For a Heroic game, which has no launch options line, `launch_has` looks at
the command names in the game's wrapper list, and `env_set` and `env_unset`
look at its environment list. A Steam game that is not a native Linux game
runs through `proton`. A Heroic game runs through `proton` or `wine`
according to the type of the build it is set to use.

A fact the app could not find out never satisfies a condition. A game on
Steam's default Proton has no known family or version, so a rule with
`proton_major_max` does not match it. Diagnose prefers a missed finding to a
false one.

A rule with `app_ids` and no `log` is a known tweak for that game. It must
have severity `advice`.

## Actions

Each action is one small, reversible change to the game's settings, or an
instruction for the user. A rule may list several; they are applied together
and undone together.

| `type` | fields | effect |
|---|---|---|
| `env` | `key`, `value` | Set `KEY=value` in the launch options, before `%command%`. Replaces an existing assignment of the same key. |
| `unset_env` | `key` | Remove the assignment of `KEY` from the launch options. |
| `game_arg` | `value` | Add one argument for the game, after `%command%`. |
| `remove_word` | `value` | Remove a wrapper command (for example `gamemoderun`) from before `%command%`. |
| `default_proton` | none | Stop forcing a Proton build for this game; Steam picks one. |
| `manual` | `text` | Nothing is changed. The text tells the user what to do (install a package, verify game files). At most 300 characters. |

Limits, enforced by the loader:

- `key` matches `^[A-Za-z_][A-Za-z0-9_]*$`.
- `value` for `env` matches `^[A-Za-z0-9_.,:=/+@%-]{0,200}$`. No spaces, no
  quotes, no shell characters.
- `value` for `game_arg` matches `^[-+][A-Za-z0-9_.=:-]{1,60}$` (one switch,
  such as `-vulkan` or `+fps_max=0`).
- `value` for `remove_word` matches `^[A-Za-z0-9_.-]{1,40}$`.
- An `env` value may not contain `%command%`: Steam replaces it wherever it
  appears, also inside an assignment.
- A rule has at most 6 actions. No action is listed twice, and no two
  actions of one rule touch the same variable.
- A rule may only set (`env`) a variable whose name starts with one of
  `PROTON_`, `WINE_`, `DXVK_`, `VKD3D_`, `MESA_`, `RADV_`, `__GL_`, `__NV_`,
  `SDL_` or `MANGOHUD`. These are the families that tune Proton, Wine, the
  graphics drivers and the overlay. A list of forbidden names can never be
  complete, so setting anything else is refused: a variable ProtonShift does
  not know may decide what code a process loads.
- Inside those families, and for `unset_env` with any name, these may never
  be set or unset, because they decide what code a process loads or runs:
  `PROTON_REMOTE_DEBUG_CMD`, `SDL_DYNAMIC_API`, `LD_PRELOAD`,
  `LD_LIBRARY_PATH`, `LD_AUDIT`, `PATH`, `PYTHONPATH`, `WINEDLLPATH`,
  `WINEDLLOVERRIDES`, and any name starting with `STEAM_COMPAT_`.

- A rule that lists `heroic` and sets a variable whose name starts with
  `PROTON_` must have `runner: ["proton"]` in its `when`. On a plain Wine
  build the variable does nothing, and the finding would offer a fix that
  changes nothing.

A game argument can only be placed after `%command%`; there is no action
that puts text in front of it other than `env`. This is by construction, so a
rule cannot repeat the version 1 mistake of writing `-vulkan %command%`.

### Where an action lands

| `type` | Steam game | Heroic game |
|---|---|---|
| `env` | the launch options, before `%command%` | the game's environment list |
| `unset_env` | removed from the launch options | removed from the environment list |
| `game_arg` | the launch options, after `%command%` | added to the game's launcher arguments |
| `remove_word` | the wrapper is removed from before `%command%` | the wrapper with that command name is removed from the wrapper list |
| `default_proton` | the forced build is removed; Steam picks one | the game's own build is removed; Heroic's default build applies |
| `manual` | nothing is changed | nothing is changed |

No action adds a wrapper to a Heroic game, and none writes to a Lutris
game. For a Heroic game the change is written to that game's settings file
in Heroic's `GamesConfig` folder, into the keys Heroic reads today
(`enviromentOptions`, `wrapperOptions`, `launcherArgs`, `wineVersion`),
after a snapshot, exactly as for Steam.

## Distribution

The pack in the repository is published as a plain file so that an installed
app can use newer rules than the ones it shipped with.

- Where: the branch `fix-pack` of the ProtonShift repository holds
  `v<version>/fix_pack.json`, one file per schema version. The app downloads
  `https://raw.githubusercontent.com/I4cTime/protonshift/fix-pack/v2/fix_pack.json`.
  The address is fixed in the app. No setting, file or environment variable
  changes it.
- How it gets there: when a change to `protonshift/core/data/fix_pack.json`
  (or to the publishing workflow itself) is merged to `main`, a workflow
  checks the file once more and copies it to the branch; a file identical to
  the published one is not published again. The tests run in a job that
  cannot write to the repository, and the job that writes the branch installs
  nothing. Before the merge, CI has already refused a pack in which any
  rule fails validation, a rule without its sample in
  `tests/test_fix_pack_rules.py`, and a changed pack whose revision is not
  higher than the one on `main`.
- When the app asks: never on its own account. The user is asked once
  whether ProtonShift may look for new fixes; after a yes it asks at most
  once a day, and "Check now" in Settings asks at any time. The request is a
  plain download. It carries the app's name and version and nothing about
  the user's games or machine.
- The download: HTTPS only, from that one address. A redirect is not
  followed, an answer other than 200 is a failed check, and a body larger
  than the pack size limit (2 MB) is refused.

A downloaded pack gets no more room than the bundled one. It goes through
the same loader, with every limit in this document, and it is used only when
all of these hold:

1. The file is a pack this app understands: valid JSON without repeated
   keys, the right `format`, exactly this app's `version`, a valid
   `revision`, no unknown key at the top.
2. Its revision is higher than that of the pack in use, whether that is the
   bundled one or an earlier download. An older or equal pack is never
   taken, so a pack cannot be rolled back from outside.
3. At least one rule loads. A rule that fails validation is dropped, as for
   any pack, and the others are used; an app that is older than a rule
   skips that rule and keeps the rest. A pack in which no rule loads is
   refused, because it would replace working rules with nothing.

A pack that fails any of the three is discarded whole and the pack in use
stays. The accepted file is kept in `~/.config/protonshift/fix-pack/` and is
read through the same loader every time, so a copy that was changed on disk
is checked like a fresh download. When the app itself is updated and its
bundled pack is at least as new, the bundled pack is used. "Back to the
built-in fixes" deletes the downloaded file, and the app remembers which
revision was left: the daily check does not take that revision again, only a
higher one. "Check now" takes any revision higher than the pack in use,
the one that was left included.

The whole pack in use comes from one file: rules from the bundled and the
downloaded pack are never mixed. While a downloaded pack is in use, Diagnose
says so on every finding that comes from a rule and names the revision.
Nothing a rule proposes is applied without the preview and the user's click,
whichever pack the rule came from. To withdraw a rule, publish a pack with a
higher revision that no longer has it.

A higher schema `version` is published as its own file next to the old one,
so an app only ever downloads packs of the version it understands.

## User fixes

A file under `~/.config/protonshift/fixes/<appid>.json` is a list of
version 1 entries:

```json
[ { "title": "...", "description": "...", "type": "env", "key": "DXVK_HUD", "value": "fps" } ]
```

`type` is `env` (uses `key` and `value`) or `launch_arg` (uses `value`).
Each entry is shown in Diagnose as an `advice` finding marked as the user's
own. An entry with no `type` is read as `env`, as version 1 did. The file is
named after a Steam App ID, and user fixes are offered for Steam games only.

A user entry is the user's own text on the user's own machine, so it is not
held to the pack's limits: any variable name that matches the key pattern may
be set, and the value may hold spaces and punctuation
(`WINEDLLOVERRIDES=d3d9=n;dinput8=n,b`). ProtonShift writes such a value in
single quotes so the shell takes it as one word and runs none of it. Three
things are still refused, because quoting cannot make them safe: a value
with a single quote, with a line break or NUL, or with `%command%` (Steam
replaces that before the shell sees the line). The change is shown before it
is applied, like any other. A `launch_arg` value that contains `%command%`
is merged the way the app merges any snippet; one without it is treated as
game arguments.

## Adding a rule

1. Find the source: the line in upstream code that prints the message, a
   public issue where the fix was confirmed, or a documentation page.
2. Write the narrowest match that fits. For a log rule, copy the fixed part
   of the message; do not match on `err:` or `fixme:` alone.
3. Check that the line does not also appear in the log of a game that runs
   fine. Many `fixme:` and some `err:` lines do.
4. Add the rule to `fix_pack.json`, set `verified` to today, raise
   `revision`.
5. Add the rule's sample to `tests/test_fix_pack_rules.py`: for a log rule
   the real log line it must match, for any other rule its expected shape.
6. Run `python -m protonshift.core.fix_pack_check protonshift/core/data/fix_pack.json`
   and `pytest tests/test_fix_pack.py tests/test_fix_pack_rules.py`.

`docs/adding-a-fix.md` walks through these steps with an example.

To extend a rule to Heroic games, check that the line is printed by Wine,
DXVK or VKD3D themselves (Proton's own script lines only reach a Steam
log), that the remedy works outside Steam, and whether it needs a Proton
build. Then add `"launchers": ["steam", "heroic"]`, and `runner` where it
applies.
