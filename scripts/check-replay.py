#!/usr/bin/env python3
"""Check option-quote coverage in a baked replay day.

The day file stores the first chain book in full and later prints as the
strikes that changed. This rebuilds the book, writes an HTML strike cloud
(time × strike), and reports gaps.

  python scripts/check-replay.py replay/2026-11-24.json
  python scripts/check-replay.py replay/*.json

A chain beat can be absent from the file because the baker drops a timestamp
when every quote is unchanged. A 4 second gap is one quiet or missed 2 second
beat. The chain stopping while SPX continues is data the tape does not have.
"""

from __future__ import annotations

import argparse
import bisect
import json
import statistics
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

_ET = ZoneInfo("America/New_York")
_STEP = 5.0
_SECOND = 1_000_000_000
# Same limit bake-replay uses when deciding a day file is complete.
_CHAIN_LAG = 15 * 60
_FROZEN = 15 * 60
_OPEN_MAX = 15 * 60


@dataclass
class Tape:
    times: list[int]
    values: list[float]
    gaps: list[tuple[int, int]]

    def spot(self, stamp: int) -> float | None:
        index = bisect.bisect_right(self.times, stamp) - 1
        if index < 0:
            return None
        return self.values[index]


@dataclass
class Report:
    path: Path
    day: str
    version: object
    tape: Tape
    chain_stamps: list[int]
    chain_step: int
    missing_beats: list[int]
    growth: list[tuple[int, int, float, float]]
    holes: list[tuple[float, int, int]]
    nulls: int
    crossed: int
    outside: list[tuple[int, float, float, float]]
    min_cushion: float | None
    wing_short: int
    frozen: list[tuple[float, int, int, tuple]]
    bad_rows: int
    strikes: list[float]
    session: dict
    open_cloud: dict
    missing: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("paths", nargs="+", help="replay JSON files or a directory of them")
    parser.add_argument(
        "--html",
        type=Path,
        default=None,
        help="HTML file for one day, or a directory when several days are checked",
    )
    parser.add_argument("--no-html", action="store_true", help="print the text report only")
    args = parser.parse_args(argv)
    paths = _collect(args.paths)
    if not paths:
        print("no replay files", file=sys.stderr)
        return 1
    failed = 0
    for index, path in enumerate(paths):
        if index:
            print()
        try:
            report = analyze(path)
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            print(f"{path}  {exc}", file=sys.stderr)
            failed += 1
            continue
        _print_report(report)
        if report.missing:
            failed += 1
        if args.no_html:
            continue
        dest = _html_dest(path, args.html, len(paths))
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(_render_html(report), encoding="utf-8")
        print(f"graph  {dest}")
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


def _html_dest(path: Path, html: Path | None, count: int) -> Path:
    if html is None:
        return path.parent / "quality" / f"{path.stem}.html"
    if count == 1 and html.suffix == ".html":
        return html
    return html / f"{path.stem}.html"


def analyze(path: Path) -> Report:
    payload = json.loads(path.read_text())
    if not isinstance(payload, dict):
        raise ValueError("replay file is not an object")
    tape = _tape(payload.get("tape"))
    stamps, updates, bad_rows = _chain_prints(payload.get("chains"))
    if not stamps:
        raise ValueError("no chain prints")
    step = _chain_step(stamps)
    book: dict[float, tuple] = {}
    changed_at: dict[float, int] = {}
    growth: list[tuple[int, int, float, float]] = []
    holes = _HoleTrack()
    nulls = 0
    crossed = 0
    for stamp, rows in zip(stamps, updates, strict=True):
        seen = len(book)
        for strike, quote in rows:
            if book.get(strike) != quote:
                changed_at[strike] = stamp
            book[strike] = quote
            nulls += _null_fields(quote)
            crossed += _crossed_fields(quote)
        if len(book) != seen:
            growth.append((stamp, len(book), min(book), max(book)))
        holes.observe(stamp, book)
    holes.close(stamps[-1])

    outside, min_cushion, wing_short = _walk_spot(tape, stamps, updates)
    frozen = _frozen(book, changed_at, stamps[-1])
    strikes = _axis(list(book))
    session_end = tape.times[-1] if tape.times else stamps[-1]
    session_start = min(stamps[0], tape.times[0] if tape.times else stamps[0])
    bucket = _session_bucket(session_end - session_start, step)
    session = _snapshot(tape, stamps, updates, strikes, session_start, session_end, bucket)
    open_end = min(session_end, session_start + _OPEN_MAX)
    open_cloud = _snapshot(tape, stamps, updates, strikes, session_start, open_end, step)
    report = Report(
        path=path,
        day=str(payload.get("day") or path.stem),
        version=payload.get("version"),
        tape=tape,
        chain_stamps=stamps,
        chain_step=step,
        missing_beats=_missing_beats(stamps, step),
        growth=growth,
        holes=holes.ranges,
        nulls=nulls,
        crossed=crossed,
        outside=outside,
        min_cushion=min_cushion,
        wing_short=wing_short,
        frozen=frozen,
        bad_rows=bad_rows,
        strikes=strikes,
        session=session,
        open_cloud=open_cloud,
    )
    _judge(report)
    return report


def _tape(raw: object) -> Tape:
    times: list[int] = []
    values: list[float] = []
    gaps: list[tuple[int, int]] = []
    if not isinstance(raw, list):
        return Tape(times, values, gaps)
    previous: int | None = None
    for point in raw:
        if not isinstance(point, dict):
            continue
        stamp = point.get("time")
        value = point.get("value")
        if isinstance(stamp, bool) or not isinstance(stamp, (int, float)):
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        stamp = int(stamp)
        if previous is not None and stamp > previous + 1:
            gaps.append((previous, stamp - previous))
        previous = stamp
        times.append(stamp)
        values.append(float(value))
    return Tape(times, values, gaps)


def _chain_prints(raw: object) -> tuple[list[int], list[list[tuple[float, tuple]]], int]:
    if not isinstance(raw, dict):
        return [], [], 0
    parsed: list[tuple[int, list[tuple[float, tuple]]]] = []
    bad = 0
    for key, rows in raw.items():
        try:
            stamp = int(key)
        except (TypeError, ValueError):
            bad += 1
            continue
        if not isinstance(rows, list):
            bad += 1
            continue
        book: list[tuple[float, tuple]] = []
        for row in rows:
            quote = _quote(row)
            if quote is None:
                bad += 1
                continue
            book.append(quote)
        if book:
            parsed.append((stamp, book))
    parsed.sort(key=lambda item: item[0])
    return [item[0] for item in parsed], [item[1] for item in parsed], bad


def _quote(row: object) -> tuple[float, tuple] | None:
    if not isinstance(row, list) or len(row) < 5 or isinstance(row[0], bool):
        return None
    if not isinstance(row[0], (int, float)):
        return None
    sides: list[float | None] = []
    for value in row[1:5]:
        if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
            if value is not None:
                return None
            sides.append(None)
        else:
            sides.append(float(value))
    return round(float(row[0]), 2), (sides[0], sides[1], sides[2], sides[3])


def _chain_step(stamps: list[int]) -> int:
    if len(stamps) < 2:
        return 60 if stamps and stamps[0] < _SECOND else 2
    gaps = [b - a for a, b in zip(stamps, stamps[1:], strict=False)]
    return max(1, int(statistics.median(gaps)))


def _missing_beats(stamps: list[int], step: int) -> list[int]:
    missing: list[int] = []
    for left, right in zip(stamps, stamps[1:], strict=False):
        cursor = left + step
        while cursor < right:
            missing.append(cursor)
            cursor += step
    return missing


def _null_fields(quote: tuple) -> int:
    return sum(1 for side in quote if side is None)


def _crossed_fields(quote: tuple) -> int:
    crossed = 0
    call_bid, call_ask, put_bid, put_ask = quote
    if call_bid is not None and call_ask is not None and call_bid > call_ask:
        crossed += 1
    if put_bid is not None and put_ask is not None and put_bid > put_ask:
        crossed += 1
    return crossed


class _HoleTrack:
    def __init__(self) -> None:
        self._open: dict[float, int] = {}
        self.ranges: list[tuple[float, int, int]] = []

    def observe(self, stamp: int, book: dict[float, tuple]) -> None:
        missing = set(_holes(book))
        for strike in list(self._open):
            if strike not in missing:
                self.ranges.append((strike, self._open.pop(strike), stamp))
        for strike in missing:
            self._open.setdefault(strike, stamp)

    def close(self, stamp: int) -> None:
        for strike, started in self._open.items():
            self.ranges.append((strike, started, stamp))
        self._open.clear()


def _holes(book: dict[float, tuple]) -> list[float]:
    if len(book) < 2:
        return []
    low, high = min(book), max(book)
    missing: list[float] = []
    strike = low
    while strike <= high + 1e-9:
        if strike not in book:
            missing.append(strike)
        strike = round(strike + _STEP, 2)
    return missing


def _walk_spot(
    tape: Tape,
    stamps: list[int],
    updates: list[list[tuple[float, tuple]]],
) -> tuple[list[tuple[int, float, float, float]], float | None, int]:
    """SPX vs the carried strike envelope on every tape second."""
    book: dict[float, tuple] = {}
    chain_at = 0
    outside: list[tuple[int, float, float, float]] = []
    min_cushion: float | None = None
    wing_short = 0
    low = high = None
    for stamp, spot in zip(tape.times, tape.values, strict=True):
        while chain_at < len(stamps) and stamps[chain_at] <= stamp:
            for strike, quote in updates[chain_at]:
                book[strike] = quote
            chain_at += 1
            if book:
                low, high = min(book), max(book)
        if low is None or high is None:
            continue
        cushion = min(spot - low, high - spot)
        if min_cushion is None or cushion < min_cushion:
            min_cushion = cushion
        if cushion < 0:
            outside.append((stamp, spot, low, high))
        if spot - 50 < low - 1e-9 or spot + 50 > high + 1e-9:
            wing_short += 1
    return outside, min_cushion, wing_short


def _frozen(
    book: dict[float, tuple],
    changed_at: dict[float, int],
    chain_end: int,
) -> list[tuple[float, int, int, tuple]]:
    found: list[tuple[float, int, int, tuple]] = []
    if not book:
        return found
    for strike, quote in book.items():
        last = changed_at.get(strike, chain_end)
        age = chain_end - last
        if age >= _FROZEN:
            found.append((strike, last, age, quote))
    found.sort(key=lambda item: (-item[2], item[0]))
    return found


def _axis(strikes: list[float]) -> list[float]:
    if not strikes:
        return []
    low, high = min(strikes), max(strikes)
    grid: list[float] = []
    strike = low
    while strike <= high + 1e-9:
        grid.append(strike)
        strike = round(strike + _STEP, 2)
    return sorted(set(grid) | set(strikes), reverse=True)


def _session_bucket(span: int, step: int) -> int:
    raw = max(step, span // 800)
    for bucket in (2, 5, 10, 15, 30, 60, 120, 300):
        if raw <= bucket:
            return max(bucket, step)
    return max(600, step)


def _snapshot(
    tape: Tape,
    stamps: list[int],
    updates: list[list[tuple[float, tuple]]],
    strikes: list[float],
    start: int,
    end: int,
    bucket: int,
) -> dict:
    """Book carried to each column. Copies the book only on those columns."""
    ages: list[int] = []
    quotes: list[float | None] = []
    spots: list[float | None] = []
    times: list[int] = []
    rows = len(strikes)
    if bucket <= 0 or rows == 0 or end < start:
        return {"t0": start, "bucket": bucket, "times": times, "spots": spots, "ages": ages, "quotes": quotes}
    wanted = list(range(start, end + 1, bucket))
    if wanted[-1] != end:
        wanted.append(end)
    book: dict[float, tuple] = {}
    changed: dict[float, int] = {}
    chain_at = 0
    chosen: list[tuple[int, float | None, dict[float, tuple], dict[float, int]]] = []
    for stamp in wanted:
        while chain_at < len(stamps) and stamps[chain_at] <= stamp:
            for strike, quote in updates[chain_at]:
                if book.get(strike) != quote:
                    changed[strike] = stamps[chain_at]
                book[strike] = quote
            chain_at += 1
        chosen.append((stamp, tape.spot(stamp), dict(book), dict(changed)))
    for stamp, spot, column, column_changed in chosen:
        times.append(stamp)
        spots.append(None if spot is None else round(spot, 2))
        low = min(column) if column else None
        high = max(column) if column else None
        for strike in strikes:
            quote = column.get(strike)
            if quote is None:
                hole = low is not None and high is not None and low <= strike <= high
                ages.append(-2 if hole else -1)
                quotes.extend((None, None, None, None))
                continue
            ages.append(max(0, stamp - column_changed.get(strike, stamp)))
            quotes.extend(_round_quote(quote))
    return {
        "t0": start,
        "bucket": bucket,
        "times": times,
        "spots": spots,
        "ages": ages,
        "quotes": quotes,
        "rows": rows,
    }


def _round_quote(quote: tuple) -> tuple:
    return tuple(None if side is None else round(side, 2) for side in quote)


def _judge(report: Report) -> None:
    tape = report.tape
    if not tape.times:
        report.missing.append("SPX tape is empty")
    else:
        missing_seconds = sum(gap - 1 for _stamp, gap in tape.gaps)
        if missing_seconds:
            worst = max(tape.gaps, key=lambda item: item[1])
            report.warnings.append(
                f"SPX tape misses {missing_seconds} seconds "
                f"(longest hole {_span(worst[1] - 1)} after {_clock(worst[0])})"
            )
    if report.bad_rows:
        report.missing.append(f"{report.bad_rows} chain rows could not be read")
    if report.missing_beats:
        groups = _group_stamps(report.missing_beats, report.chain_step)
        long = [item for item in groups if item[2] >= 3]
        short = len(groups) - len(long)
        if short:
            report.warnings.append(
                f"{len(report.missing_beats)} chain beats are absent on the {report.chain_step}s grid "
                f"({short} gaps are a single skipped beat; the baker also omits a beat when no quote changed)"
            )
        for start, end, count in long[:8]:
            report.warnings.append(
                f"chain gap {_clock(start)}–{_clock(end)} ({count} beats, {_span((count + 1) * report.chain_step)})"
            )
        if len(long) > 8:
            report.warnings.append(f"{len(long) - 8} more chain gaps of 3 or more beats")
    if tape.times and report.chain_stamps:
        lag = tape.times[-1] - report.chain_stamps[-1]
        if lag > _CHAIN_LAG:
            report.missing.append(
                f"option chain ends at {_clock(report.chain_stamps[-1])} "
                f"while SPX continues to {_clock(tape.times[-1])} ({_span(lag)} with no option quotes)"
            )
        elif lag > report.chain_step:
            report.warnings.append(
                f"option chain ends {_span(lag)} before the last SPX print ({_clock(report.chain_stamps[-1])})"
            )
    if report.holes:
        shown = ", ".join(f"{strike:g} {_clock(start)}–{_clock(end)}" for strike, start, end in report.holes[:8])
        extra = f" and {len(report.holes) - 8} more" if len(report.holes) > 8 else ""
        report.missing.append(f"5-point ladder has holes inside the cloud: {shown}{extra}")
    if report.nulls:
        report.missing.append(f"{report.nulls} bid/ask fields are null")
    if report.crossed:
        report.missing.append(f"{report.crossed} quotes are crossed (bid above ask)")
    if report.outside:
        stamp, spot, low, high = report.outside[0]
        report.missing.append(
            f"SPX leaves the quoted strikes {len(report.outside)} times "
            f"(first {_clock(stamp)} spot {spot:.2f} outside {low:g}–{high:g})"
        )
    if report.wing_short:
        report.warnings.append(
            f"50-wide wing is outside the cloud on {report.wing_short} SPX seconds ({_cushion(report.min_cushion)})"
        )
    if report.frozen:
        listed = ", ".join(f"{strike:g}" for strike, _last, _age, _quote in report.frozen[:12])
        extra = f" and {len(report.frozen) - 12} more" if len(report.frozen) > 12 else ""
        report.warnings.append(f"{len(report.frozen)} strikes do not change for 15 minutes or more: {listed}{extra}")


def _group_stamps(stamps: list[int], step: int) -> list[tuple[int, int, int]]:
    if not stamps:
        return []
    groups: list[tuple[int, int, int]] = []
    start = previous = stamps[0]
    count = 1
    for stamp in stamps[1:]:
        if stamp - previous == step:
            previous = stamp
            count += 1
            continue
        groups.append((start, previous, count))
        start = previous = stamp
        count = 1
    groups.append((start, previous, count))
    return groups


def _print_report(report: Report) -> None:
    tape = report.tape
    print(f"{report.day}  version {report.version}  {report.path}")
    if tape.times:
        missed = sum(gap - 1 for _stamp, gap in tape.gaps)
        print(
            f"tape   {_clock(tape.times[0])} → {_clock(tape.times[-1])}  "
            f"{len(tape.times)} prints  missing {missed} seconds"
        )
    else:
        print("tape   empty")
    if report.chain_stamps:
        print(
            f"chain  {_clock(report.chain_stamps[0])} → {_clock(report.chain_stamps[-1])}  "
            f"{len(report.chain_stamps)} prints  step {report.chain_step}s  "
            f"missing {len(report.missing_beats)} beats"
        )
    if report.growth:
        _stamp, count, low, high = report.growth[0]
        last_stamp, last_count, last_low, last_high = report.growth[-1]
        print(
            f"cloud  {low:g}–{high:g} ({count} strikes) at {_clock(_stamp)}  →  "
            f"{last_low:g}–{last_high:g} ({last_count}) at {_clock(last_stamp)}"
        )
        if len(report.growth) > 2:
            steps = ", ".join(f"{_clock(stamp)} {count}" for stamp, count, _low, _high in report.growth[:12])
            more = f" … +{len(report.growth) - 12}" if len(report.growth) > 12 else ""
            print(f"       grows: {steps}{more}")
    elif report.strikes:
        print(f"cloud  {report.strikes[-1]:g}–{report.strikes[0]:g} ({len(report.strikes)} strikes)")
    print(f"spot   {_cushion(report.min_cushion)}  50-wide short {report.wing_short} seconds")
    print(f"quotes null fields {report.nulls}  crossed {report.crossed}  unreadable rows {report.bad_rows}")
    if report.frozen:
        print("frozen")
        for strike, last, age, quote in report.frozen[:12]:
            call_bid, call_ask, put_bid, put_ask = quote
            print(
                f"  {strike:g}  last change {_clock(last)}  {_span(age)}  "
                f"call {_px(call_bid)}/{_px(call_ask)}  put {_px(put_bid)}/{_px(put_ask)}"
            )
    if report.missing:
        print("missing")
        for line in report.missing:
            print(f"  {line}")
    else:
        print("missing  none")
    if report.warnings:
        print("notes")
        for line in report.warnings:
            print(f"  {line}")


def _render_html(report: Report) -> str:
    payload = {
        "day": report.day,
        "strikes": report.strikes,
        "chainEnd": report.chain_stamps[-1] if report.chain_stamps else None,
        "tapeEnd": report.tape.times[-1] if report.tape.times else None,
        "session": report.session,
        "open": report.open_cloud,
    }
    data = json.dumps(payload, separators=(",", ":")).replace("<", "\\u003c")
    missing = "".join(f"<li>{_html(line)}</li>" for line in report.missing) or "<li>None.</li>"
    notes = "".join(f"<li>{_html(line)}</li>" for line in report.warnings) or "<li>None.</li>"
    growth = "".join(
        f"<li>{_html(_clock(stamp))} · {count} strikes · {low:g}–{high:g}</li>"
        for stamp, count, low, high in report.growth
    )
    return _PAGE.format(
        day=_html(report.day), data=data, missing=missing, notes=notes, growth=growth or "<li>None.</li>"
    )


def _html(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def _cushion(points: float | None) -> str:
    if points is None:
        return "no SPX inside the chain window"
    if points < 0:
        return f"SPX runs {-points:.1f} pts outside the cloud"
    return f"thinnest cushion {points:.1f} pts"


def _clock(stamp: int) -> str:
    return datetime.fromtimestamp(stamp, _ET).strftime("%H:%M:%S")


def _span(seconds: int) -> str:
    seconds = max(0, int(seconds))
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}h {minutes}m" if not secs else f"{hours}h {minutes}m {secs}s"
    if minutes:
        return f"{minutes}m {secs}s" if secs else f"{minutes}m"
    return f"{secs}s"


def _px(value: float | None) -> str:
    if value is None:
        return "—"
    return f"{value:.2f}"


_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>{day} strike cloud</title>
<style>
  :root {{ color-scheme: dark; }}
  body {{ margin: 0; background: #0e1014; color: #e7e4dc; font: 14px/1.45 ui-sans-serif, system-ui, sans-serif; }}
  main {{ max-width: 1180px; margin: 0 auto; padding: 24px 20px 48px; }}
  h1 {{ font-size: 22px; font-weight: 600; margin: 0 0 4px; }}
  h2 {{ font-size: 15px; font-weight: 600; margin: 28px 0 8px; }}
  p {{ margin: 0 0 12px; color: #b7b2a6; }}
  ul {{ margin: 0; padding-left: 18px; }}
  li {{ margin: 2px 0; }}
  .legend {{ display: flex; flex-wrap: wrap; gap: 14px; margin: 8px 0 12px; color: #b7b2a6; }}
  .swatch {{ display: inline-block; width: 12px; height: 12px; margin-right: 6px; vertical-align: -1px; border-radius: 2px; }}
  .panel {{ background: #16181f; border: 1px solid #2a2d36; border-radius: 10px; padding: 12px; }}
  canvas {{ width: 100%; display: block; cursor: crosshair; }}
  #tip {{ position: fixed; z-index: 5; pointer-events: none; display: none; background: #1c1f28;
           border: 1px solid #3a3e4a; border-radius: 8px; padding: 8px 10px; font: 12px/1.4 ui-monospace, monospace;
           white-space: pre; }}
</style>
</head>
<body>
<main>
  <h1>{day} option strikes</h1>
  <p>Each cell is one strike. The white line is SPX. The cloud grows as new strikes are added. Color is how long the quote has gone without a change.</p>
  <div class="legend">
    <span><i class="swatch" style="background:#3ecf6e"></i>changed within 2 minutes</span>
    <span><i class="swatch" style="background:#e0b341"></i>quiet 2–15 minutes</span>
    <span><i class="swatch" style="background:#e06a2f"></i>frozen 15 minutes or more</span>
    <span><i class="swatch" style="background:#e23d3d"></i>hole in the 5-point ladder</span>
    <span><i class="swatch" style="background:#16181f; box-shadow: inset 0 0 0 1px #333"></i>not in the book yet</span>
  </div>
  <h2>First 15 minutes</h2>
  <p>One column per chain beat, so each new strike is visible as the book opens.</p>
  <div class="panel"><canvas id="open"></canvas></div>
  <h2>Full session</h2>
  <p>SPX through the close. After the chain stops, cells age because no new option quote arrives.</p>
  <div class="panel"><canvas id="session"></canvas></div>
  <h2>Missing</h2>
  <ul>{missing}</ul>
  <h2>Notes</h2>
  <ul>{notes}</ul>
  <h2>Strike count</h2>
  <ul>{growth}</ul>
</main>
<div id="tip"></div>
<script>
const DATA = {data};
const tip = document.getElementById("tip");
const fmt = new Intl.DateTimeFormat("en-US", {{
  timeZone: "America/New_York", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false
}});

function color(age) {{
  if (age === -2) return "#e23d3d";
  if (age < 0) return "#12141a";
  if (age <= 120) return "#3ecf6e";
  if (age <= 900) return "#e0b341";
  return "#e06a2f";
}}

function draw(canvas, block) {{
  const strikes = DATA.strikes;
  const rows = strikes.length;
  const cols = block.spots.length;
  const dpr = window.devicePixelRatio || 1;
  const cssW = canvas.clientWidth || 800;
  const cellH = rows > 80 ? 7 : 12;
  const padL = 64, padR = 16, padT = 14, padB = 36;
  const cssH = padT + rows * cellH + padB;
  canvas.style.height = cssH + "px";
  canvas.width = Math.round(cssW * dpr);
  canvas.height = Math.round(cssH * dpr);
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.fillStyle = "#16181f";
  ctx.fillRect(0, 0, cssW, cssH);
  const plotW = cssW - padL - padR;
  const plotH = rows * cellH;
  const cw = cols ? plotW / cols : plotW;
  const ages = block.ages;
  for (let c = 0; c < cols; c++) {{
    for (let r = 0; r < rows; r++) {{
      ctx.fillStyle = color(ages[c * rows + r]);
      ctx.fillRect(padL + c * cw, padT + r * cellH, Math.max(1, Math.ceil(cw)), cellH - 1);
    }}
  }}
  const yTop = strikes[0];
  const yBot = strikes[rows - 1];
  const span = (yTop - yBot) || 1;
  ctx.beginPath();
  ctx.strokeStyle = "#f4f7fb";
  ctx.lineWidth = 1.5;
  let moved = false;
  for (let c = 0; c < cols; c++) {{
    const spot = block.spots[c];
    if (spot == null) continue;
    const x = padL + (c + 0.5) * cw;
    const y = padT + ((yTop - spot) / span) * plotH;
    if (!moved) {{ ctx.moveTo(x, y); moved = true; }}
    else ctx.lineTo(x, y);
  }}
  ctx.stroke();
  if (DATA.chainEnd != null && block.times.length) {{
    const t0 = block.times[0];
    const t1 = block.times[block.times.length - 1];
    if (DATA.chainEnd > t0 && DATA.chainEnd < t1) {{
      const x = padL + ((DATA.chainEnd - t0) / (t1 - t0)) * plotW;
      ctx.setLineDash([4, 4]);
      ctx.strokeStyle = "#9aa3b5";
      ctx.beginPath();
      ctx.moveTo(x, padT);
      ctx.lineTo(x, padT + plotH);
      ctx.stroke();
      ctx.setLineDash([]);
    }}
  }}
  ctx.fillStyle = "#9aa3b5";
  ctx.font = "11px ui-sans-serif, system-ui, sans-serif";
  const every = Math.max(1, Math.ceil(13 / cellH));
  strikes.forEach((strike, r) => {{
    if (r % every && r !== rows - 1) return;
    ctx.fillText(String(strike), 8, padT + r * cellH + cellH - 2);
  }});
  ctx.textAlign = "center";
  const ticks = Math.min(8, cols);
  for (let i = 0; i < ticks; i++) {{
    const c = Math.round(i * (cols - 1) / Math.max(1, ticks - 1));
    const label = fmt.format(new Date(block.times[c] * 1000));
    const half = ctx.measureText(label).width / 2;
    const x = Math.max(half + 4, Math.min(cssW - half - 4, padL + (c + 0.5) * cw));
    ctx.fillText(label, x, cssH - 12);
  }}
  ctx.textAlign = "left";
  canvas._plot = {{ padL, padT, padR, cellH, cw, cols, rows, plotH, block }};
}}

function bind(canvas) {{
  canvas.addEventListener("mousemove", (event) => {{
    const plot = canvas._plot;
    if (!plot) return;
    const rect = canvas.getBoundingClientRect();
    const x = event.clientX - rect.left - plot.padL;
    const y = event.clientY - rect.top - plot.padT;
    const col = Math.floor(x / plot.cw);
    const row = Math.floor(y / plot.cellH);
    if (col < 0 || row < 0 || col >= plot.cols || row >= plot.rows) {{
      tip.style.display = "none";
      return;
    }}
    const block = plot.block;
    const age = block.ages[col * plot.rows + row];
    const q = col * plot.rows * 4 + row * 4;
    const strike = DATA.strikes[row];
    const when = fmt.format(new Date(block.times[col] * 1000));
    const spot = block.spots[col];
    let state = "not in the book";
    if (age === -2) state = "hole in the 5-point ladder";
    else if (age >= 0) {{
      const quote = block.quotes.slice(q, q + 4).map((side) => side == null ? "—" : Number(side).toFixed(2));
      state = "call " + quote[0] + " / " + quote[1] + "\\nput  " + quote[2] + " / " + quote[3] + "\\nlast change " + age + "s ago";
    }}
    tip.textContent = when + "\\n" + strike + "\\n" + state + (spot == null ? "" : "\\nSPX " + spot.toFixed(2));
    tip.style.display = "block";
    tip.style.left = Math.min(event.clientX + 14, window.innerWidth - 220) + "px";
    tip.style.top = (event.clientY + 14) + "px";
  }});
  canvas.addEventListener("mouseleave", () => {{ tip.style.display = "none"; }});
}}

function paint() {{
  draw(document.getElementById("open"), DATA.open);
  draw(document.getElementById("session"), DATA.session);
}}
bind(document.getElementById("open"));
bind(document.getElementById("session"));
paint();
window.addEventListener("resize", paint);
</script>
</body>
</html>
"""


if __name__ == "__main__":
    raise SystemExit(main())
