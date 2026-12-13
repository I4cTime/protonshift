"""Check a fix pack file: ``python -m protonshift.core.fix_pack_check PACK [--newer-than OLD]``.

For contributors and CI. A pack passes when it loads and no rule is
rejected (the loader alone would drop a bad rule and carry on; a published
pack must have none). With ``--newer-than`` its revision must also be higher
than the one in OLD, unless the two files are byte-identical.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import fix_pack


def _revision_of(path: Path) -> str:
    return fix_pack.load_pack(path).revision


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="fix_pack_check", description="Check a ProtonShift fix pack.")
    parser.add_argument("pack", type=Path, help="the pack file to check")
    parser.add_argument("--newer-than", type=Path, metavar="OLD",
                        help="require a revision higher than this pack's, unless the files are identical")
    args = parser.parse_args(argv)
    try:
        return _check(args)
    except Exception as exc:  # noqa: BLE001 - a contributor gets a plain line, not a traceback
        print(f"{args.pack}: could not be checked ({type(exc).__name__})", file=sys.stderr)
        return 1


def _check(args: argparse.Namespace) -> int:
    try:
        pack = fix_pack.load_pack(args.pack)
    except fix_pack.PackError as exc:
        print(f"{args.pack}: {exc}", file=sys.stderr)
        return 1
    if pack.rejected:
        for rule_id, reason in pack.rejected:
            print(f"{rule_id}: {reason}", file=sys.stderr)
        return 1
    if not pack.rules:
        print("pack: holds no rule", file=sys.stderr)
        return 1

    if args.newer_than is not None:
        try:
            same = args.pack.read_bytes() == args.newer_than.read_bytes()
        except OSError as exc:
            print(f"{args.newer_than}: cannot read the old pack ({exc.strerror or exc})", file=sys.stderr)
            return 1
        if not same:
            try:
                old = _revision_of(args.newer_than)
                higher = fix_pack.revision_key(pack.revision) > fix_pack.revision_key(old)
            except fix_pack.PackError as exc:
                print(f"{args.newer_than}: cannot read the old revision ({exc})", file=sys.stderr)
                return 1
            if not higher:
                print(f"revision: {pack.revision} is not higher than {old}", file=sys.stderr)
                return 1

    print(f"revision {pack.revision}, {len(pack.rules)} rules")
    return 0


if __name__ == "__main__":
    sys.exit(main())
