# Adding a fix

This guide takes you from a line in a game's log to a rule that is merged and
published, where ProtonShift installs can pick it up without an app update.
You do not need to have seen the repository before. If you only want to tell us about a fix and leave the rule to someone
else, open the [Report a fix](https://github.com/I4cTime/protonshift/issues/new?template=fix_report.yml)
form instead.

The reference for everything below is [fix-pack.md](fix-pack.md). This guide
does not repeat its tables; it links to the part you need.

## What a rule is

A rule recognises one situation (a line in the Proton log, a setting, a known
game), says what it means in plain words, and proposes a small change the user
can preview and undo. The rules live in one file,
`protonshift/core/data/fix_pack.json`. See
[File shape](fix-pack.md#file-shape) and [A rule](fix-pack.md#a-rule).

## What a rule cannot do

Rules are data, and the format is strict on purpose, so do not start a rule
that needs any of these. It will be refused.

- Put free text into the launch options. A rule can only name a variable, a
  value from a narrow character set, one game argument or a wrapper to remove
  ([Actions](fix-pack.md#actions)).
- Set a variable outside the listed families (`PROTON_`, `WINE_`, `DXVK_` and
  so on), or any of the never-allowed names such as `LD_PRELOAD`.
- Change a Lutris game. Lutris keeps no log of a game's last run and
  ProtonShift does not change its settings
  ([Matching](fix-pack.md#matching)).
- Add a web address to a title, a cause or a text. The one link is `source`.
- Match every game with no log line, app id or launch option to anchor on.

## 1. Find the source

A rule needs a `source`: an `https://` link where someone can check both the
problem and the remedy. It can be the upstream code that prints the log line,
a public issue where the fix was confirmed, or documentation. Its host must
be one of the hosts listed under [A rule](fix-pack.md#a-rule) (GitHub, the
WineHQ GitLab and bugzilla, and a few others). The link opens in the user's
browser from inside the app, so it can only point at places rules are drawn
from, and a reviewer uses it to check your rule.

## 2. A worked example

The rule `wineserver-stuck` is in the pack today. Its log line comes from Wine:

```
wine: a wine server seems to be running, but I cannot connect to it.
```

The rule, as it is in `fix_pack.json`:

```json
{
  "id": "wineserver-stuck",
  "title": "A leftover Wine process is blocking the game",
  "cause": "Wine found a Wine server still running for this prefix but could not connect to it. It is usually left behind by an earlier game session that did not exit cleanly.",
  "severity": "blocking",
  "match": {
    "launchers": ["steam", "heroic"],
    "log": ["a wine server seems to be running, but I cannot connect to it"]
  },
  "actions": [
    {
      "type": "manual",
      "text": "Quit Steam completely (Steam menu, Exit) so the leftover process ends, or restart the computer, then start the game again. For a Heroic game, restart the computer: closing Heroic does not end that process."
    }
  ],
  "source": "https://github.com/ValveSoftware/wine/blob/e60892cc2398b0a83c332a2078c7b85e47bdb42b/dlls/ntdll/unix/server.c#L1396",
  "verified": "2026-11-17"
}
```

Things to copy from it:

- The `log` expression is the fixed part of the message, not `err:` alone. It
  must hold at least 8 literal characters in a row.
- `source` points at the exact line of upstream code, pinned to a commit.
- The remedy is a `manual` action, because nothing in the launch options
  fixes a leftover process. A rule that can fix a setting uses `env`,
  `unset_env`, `game_arg`, `remove_word` or `default_proton` instead.
- `verified` is the date you checked the rule against its source.

Before you write the match, check that the line does not also appear in the
log of a game that runs fine. Many `fixme:` and some `err:` lines do.

## 3. Add the sample

`tests/test_fix_pack_rules.py` fails the build for a rule without a sample.
For a log rule, add the real line to the `MATCHES` list. This is the entry for
the rule above:

```python
("wineserver-stuck", "wine: a wine server seems to be running, but I cannot connect to it."),
```

A rule with no log part (a setting or a known game) goes into `SETTINGS`
instead, with its expected shape. If the rule needs a second line to be
sure (`log_also`), the second line goes into `CONTEXT`.

The same file holds a list of healthy lines, taken from the logs of games that
run fine. One test checks that no rule matches any of them. If your rule trips
it, the match is too broad: narrow it, do not change the healthy line.

## 4. Raise the revision

Every change to the pack needs a higher `revision` at the top of the file
(`YYYY.MM.N`, see [File shape](fix-pack.md#file-shape)). CI compares your file
with the one on `main` and fails a pull request whose revision is not higher.

If CI says the revision is not higher because another change was merged
first, update your branch from `main` (`git merge origin/main` or a rebase),
resolve the conflict in `fix_pack.json` if there is one, and raise the
revision again so it is above the new one.

## 5. Run the checks

Set up the dev environment as in [CONTRIBUTING.md](../CONTRIBUTING.md)
(`pip install -e ".[dev]"` in a virtual environment, or `./run.sh` once). Then
run both of these from the repository root:

```bash
python -m protonshift.core.fix_pack_check protonshift/core/data/fix_pack.json
pytest tests/test_fix_pack.py tests/test_fix_pack_rules.py
```

The first loads the pack the way the app does and reports any rule it would
reject. The second runs the sample tests. Add a line under `[Unreleased]` in
`CHANGELOG.md` if the rule is user-facing, then open a pull request against
`main`. The template has a line for pack changes.

## What a reviewer looks for

- The `source` shows both the situation and the remedy, and its host is allowed.
- The match is narrow and the line is real, not a guess. The sample is the
  actual log line.
- The rule does not match a healthy game, and `launchers` lists Heroic only
  when the line and the remedy were checked there.
- The text is plain and short, says what to do, and does not promise more than
  the source does.
- The severity fits: `blocking` only when the game will not start.
- `revision` is raised and `verified` is today's date.

## After the merge

A workflow copies the file to the `fix-pack` branch within a few minutes of
the merge ([Distribution](fix-pack.md#distribution)). Apps whose user has
allowed it look for new rules at most once a day, so the rule reaches them
without an app release. Everyone else gets it in the next release, when the
bundled pack is updated. To take a rule back, publish a pack with a higher
revision that no longer has it.
