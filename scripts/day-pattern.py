#!/usr/bin/env python3
"""Score SPX replay tapes as an expected-move EKG and store day fingerprints.

  python scripts/day-pattern.py replay/2026-11-25.json
  python scripts/day-pattern.py replay/*.json
  python scripts/day-pattern.py --like 2026-11-25

Each day writes patterns/YYYY-MM-DD.json and an HTML chart beside it.
--like ranks other fingerprints by path shape and by the chop-versus-trend scores.
A close match says the paths rhyme. It does not say tomorrow will repeat.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main(argv: list[str] | None = None) -> int:
    sys.path.insert(0, str(ROOT / "src"))
    from iron_fly.day_pattern import (
        format_card,
        format_matches,
        load_library,
        neighbors,
        score_file,
        write_chart,
        write_fingerprint,
    )

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("paths", nargs="*", help="replay JSON files or a directory of them")
    parser.add_argument("--like", metavar="DATE", help="rank stored patterns against this session (YYYY-MM-DD)")
    parser.add_argument("--patterns", type=Path, default=ROOT / "patterns", help="fingerprint directory")
    parser.add_argument("--no-html", action="store_true", help="write the JSON fingerprint only")
    args = parser.parse_args(argv)
    paths = _collect(args.paths)
    if not paths and not args.like:
        parser.error("pass replay files or --like")

    failed = 0
    for index, path in enumerate(paths):
        if index:
            print()
        if not path.is_file():
            print(f"{path}  not a file", file=sys.stderr)
            failed += 1
            continue
        try:
            pattern = score_file(path)
        except (OSError, ValueError) as exc:
            print(f"{path}  {exc}", file=sys.stderr)
            failed += 1
            continue
        dest = write_fingerprint(pattern, args.patterns)
        print(format_card(pattern))
        print(f"wrote  {dest}")
        if args.no_html:
            continue
        chart = write_chart(pattern, args.patterns)
        print(f"graph  {chart}")

    if args.like:
        try:
            library = load_library(args.patterns)
        except (OSError, ValueError) as exc:
            print(exc, file=sys.stderr)
            return 1
        target = next((item for item in library if item.day == args.like), None)
        if target is None:
            print(f"no fingerprint for {args.like} in {args.patterns}", file=sys.stderr)
            return 1
        if paths:
            print()
        print(format_matches(target, neighbors(target, library)))
    return 1 if failed else 0


def _collect(raw_paths: list[str]) -> list[Path]:
    found: list[Path] = []
    for raw in raw_paths:
        path = Path(raw)
        if path.is_dir():
            found.extend(sorted(item for item in path.glob("*.json") if item.stem[:1].isdigit()))
        else:
            found.append(path)
    return found


if __name__ == "__main__":
    raise SystemExit(main())
