#!/usr/bin/env python3
"""Replay Jim Olson's 0DTE iron fly on baked session tapes.

  python scripts/jim-olson.py
  python scripts/jim-olson.py --day 2026-11-25
  python scripts/jim-olson.py --last 10
  python scripts/jim-olson.py --wings 60 --target 1.50 --cushion 0.20

The open chain is collected 60 points either side of the at-the-money strike,
so 60 is the widest fly the open can actually price. A day that cannot quote
60, or whose 60-wide market is broken, steps down by 5.

Entry is the 09:30:15 mid, on the nearest 5-point strike, inside the first
minute. The profit order is the credit minus $1.50 and counts only after the
mid trades the cushion through it. A breakeven cross pays the ask. One stop
opens a second fly at the new price. A fly still open at 16:00 settles at
intrinsic value. One contract, no commissions.

The half-off, the 11:00 deadline, and tightening the exit when price tests the
stop are judgment in the notes and are not applied here.
"""

from __future__ import annotations

import argparse
import sys
from datetime import date, datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
ET = ZoneInfo("America/New_York")
ENTRY = time(9, 30, 15)
DEADLINE = time(9, 31, 0)
CLOSE = time(16, 0, 0)


def main(argv: list[str] | None = None) -> int:
    sys.path.insert(0, str(ROOT / "src"))
    from iron_fly.domain.market import mid
    from iron_fly.jim_olson import package_quote, simulate
    from iron_fly.quotes.replay import ChainCursor, read_cached_day, release_cached_day

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--day", action="append", default=[], help="session YYYY-MM-DD; repeat to run several")
    parser.add_argument("--last", type=int, metavar="N", help="the N newest replay files")
    parser.add_argument("--replay", type=Path, default=ROOT / "replay", help="replay directory")
    parser.add_argument("--wings", type=int, default=60, help="widest wing to use (default 60)")
    parser.add_argument("--target", type=float, default=1.50, help="profit in points (default 1.50)")
    parser.add_argument("--cushion", type=float, default=0.20, help="mid must trade this far through the profit limit")
    args = parser.parse_args(argv)
    if args.last is not None and args.day:
        print("pass --day or --last, not both", file=sys.stderr)
        return 1
    if args.wings < 20 or args.target <= 0 or args.cushion < 0:
        print("--wings must be at least 20, --target above 0, --cushion at least 0", file=sys.stderr)
        return 1
    try:
        days = _days(args.replay, args.day, args.last)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1

    print(
        f"Jim Olson 0DTE iron fly   wings {args.wings}   target {args.target:.2f}   "
        f"cushion {args.cushion:.2f}   stop at the breakeven   one re-entry"
    )
    print("Open at 09:30:15 mid. Profit fills at the limit. A stop pays the ask. 16:00 settles intrinsic.")
    print()

    total = 0.0
    traded = 0
    quiet = 0
    failed = 0
    reasons = {"target": 0, "stop": 0, "settle": 0}
    second = 0
    narrow = 0
    up = 0
    down = 0
    for day in days:
        try:
            marks = read_cached_day(args.replay, day)
            if marks is None or not marks.tape:
                print(f"{day.isoformat():<12}{'—':>10}  no tape")
                failed += 1
                continue
            spots = [(int(point["time"]), float(point["value"])) for point in marks.tape]
            cursor = ChainCursor(day)
            bodies: dict[tuple[int, float], float] = {}

            def quote_at(stamp: int, strike: float, wings: int, _cursor=cursor, _bodies=bodies):
                _cursor.advance(stamp)
                key = (stamp, strike)
                if key not in _bodies:
                    call = mid(*_cursor.sides(strike, "call"))
                    put = mid(*_cursor.sides(strike, "put"))
                    if call is not None and put is not None:
                        _bodies[key] = round(call + put, 2)
                return package_quote(
                    _cursor.sides(strike, "call"),
                    _cursor.sides(strike, "put"),
                    _cursor.sides(strike + wings, "call"),
                    _cursor.sides(strike - wings, "put"),
                )

            trades = simulate(
                spots,
                quote_at,
                entry=_stamp(day, ENTRY),
                deadline=_stamp(day, DEADLINE),
                settle=_stamp(day, CLOSE),
                wings=args.wings,
                target=args.target,
                cushion=args.cushion,
            )
        except (OSError, ValueError) as exc:
            print(f"{day.isoformat():<12}{exc}", file=sys.stderr)
            failed += 1
            continue
        finally:
            release_cached_day(day.isoformat())

        if not trades:
            quiet += 1
            print(f"{day.isoformat():<12}{'—':>10}  no quote in the first minute")
            continue
        points = round(sum(trade.points for trade in trades), 2)
        total += points
        traded += 1
        if points > 0:
            up += 1
        elif points < 0:
            down += 1
        if len(trades) > 1:
            second += 1
        narrow += sum(1 for trade in trades if trade.wings < args.wings)
        for trade in trades:
            reasons[trade.reason] = reasons.get(trade.reason, 0) + 1
        print(f"{day.isoformat():<12}{_money(points)}  em {_em(marks.em_open):>6}")
        for trade in trades:
            print(f"  {_fly_line(trade, bodies.get((trade.opened, trade.strike)))}")

    print()
    average = total / traded if traded else 0.0
    print(
        f"{traded} traded   {quiet} no quote   {up} up   {down} down   "
        f"targets {reasons['target']}   stops {reasons['stop']}   "
        f"settled {reasons['settle']}   second flies {second}   under {args.wings}w {narrow}"
    )
    print(f"{'Total':<12}{_money(total)}   avg {_money(average)}")
    return 1 if failed else 0


def _days(replay: Path, requested: list[str], last: int | None) -> list[date]:
    found = sorted(date.fromisoformat(path.stem) for path in replay.glob("????-??-??.json") if _is_day(path.stem))
    if last is not None:
        if last < 1:
            raise ValueError("--last must be at least 1")
        if not found:
            raise ValueError(f"no replay files in {replay}")
        return found[-last:]
    if requested:
        return [date.fromisoformat(item) for item in requested]
    if not found:
        raise ValueError(f"no replay files in {replay}")
    return found


def _is_day(stem: str) -> bool:
    try:
        date.fromisoformat(stem)
    except ValueError:
        return False
    return True


def _stamp(day: date, clock: time) -> int:
    return int(datetime.combine(day, clock, tzinfo=ET).timestamp())


def _fly_line(trade, body: float | None) -> str:
    left = _clock(trade.opened)
    right = _clock(trade.closed)
    span = f"str {body:.2f}" if body is not None else "str —"
    tail = ""
    if trade.reason != "target":
        tail = f"  out {trade.debit:.2f}"
    return (
        f"{left}–{right}  {trade.reason:<6}  {trade.strike:.0f} x{trade.wings:<2}  "
        f"cr {trade.credit:.2f}  {span}  BE {trade.lower:.2f}/{trade.upper:.2f}{tail}  {_money(trade.points)}"
    )


def _clock(stamp: int) -> str:
    return datetime.fromtimestamp(stamp, ET).strftime("%H:%M:%S")


def _em(value: float | None) -> str:
    if value is None:
        return "—"
    return f"{value:.2f}"


def _money(points: float) -> str:
    return f"{round(points * 100):>+10,}"


if __name__ == "__main__":
    raise SystemExit(main())
