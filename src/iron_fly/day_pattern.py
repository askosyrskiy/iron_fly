"""Score an SPX session against the opening expected move.

The expected move is the opening ATM straddle. Price is read in those units so a
round trip and a one-way day can be compared, and so a later session can be
matched against the stored fingerprints. This is a lookalike atlas: a similar
past path is not a forecast for the next one.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from html import escape
from pathlib import Path
from zoneinfo import ZoneInfo

_ET = ZoneInfo("America/New_York")
_SESSION_MINUTES = 390
_SESSION_SECONDS = _SESSION_MINUTES * 60
_BIN_SECONDS = 300
_BINS = _SESSION_SECONDS // _BIN_SECONDS
_FLIP_BAND = 0.15
# Descriptive buckets for this tape, not the ES terciles (about 0.33 and 0.62).
_QUIET_RANGE = 0.8
_TREND = 0.65
_FEATURES = (
    "range_em",
    "trendiness",
    "flips",
    "time_outside",
    "em_vs_sqrt",
    "open_impulse_em",
)
_DAY_NAME = re.compile(r"\d{4}-\d{2}-\d{2}")
_NEIGHBORS = 5


@dataclass(frozen=True)
class Print:
    elapsed: float
    price: float
    em: float | None


@dataclass(frozen=True)
class DayPattern:
    """One cash session, scaled by the opening straddle."""

    day: str
    em_open: float
    open: float
    high: float
    low: float
    close: float
    net_em: float
    range_em: float
    max_up_em: float
    max_down_em: float
    trendiness: float
    path_efficiency: float
    flips: int
    time_outside: float
    em_vs_sqrt: float | None
    open_impulse_em: float
    label: str
    premium: str
    shape: tuple[float, ...]
    premium_path: tuple[float, ...]
    gex: None = None
    trace: tuple[float, ...] = ()
    premium_trace: tuple[float, ...] = ()
    sqrt_trace: tuple[float, ...] = ()

    def to_dict(self) -> dict:
        return {
            "day": self.day,
            "em_open": _round(self.em_open, 4),
            "open": _round(self.open, 2),
            "high": _round(self.high, 2),
            "low": _round(self.low, 2),
            "close": _round(self.close, 2),
            "net_em": _round(self.net_em, 4),
            "range_em": _round(self.range_em, 4),
            "max_up_em": _round(self.max_up_em, 4),
            "max_down_em": _round(self.max_down_em, 4),
            "trendiness": _round(self.trendiness, 4),
            "path_efficiency": _round(self.path_efficiency, 4),
            "flips": self.flips,
            "time_outside": _round(self.time_outside, 4),
            "em_vs_sqrt": None if self.em_vs_sqrt is None else _round(self.em_vs_sqrt, 4),
            "open_impulse_em": _round(self.open_impulse_em, 4),
            "label": self.label,
            "premium": self.premium,
            "shape": [_round(value, 4) for value in self.shape],
            "premium_path": [_round(value, 4) for value in self.premium_path],
            "gex": None,
        }


@dataclass(frozen=True)
class Match:
    day: str
    shape: float
    mirror: bool
    character: float
    label: str
    premium: str


def score_file(path: Path) -> DayPattern:
    payload = json.loads(path.read_text())
    if not isinstance(payload, dict):
        raise ValueError("replay file is not an object")
    day = payload.get("day")
    name = day if isinstance(day, str) and day else path.stem
    return score_payload(payload, name)


def score_payload(payload: dict, day: str | None = None) -> DayPattern:
    name = day or payload.get("day")
    if not isinstance(name, str) or not name:
        raise ValueError("session day is missing")
    return score_tape(name, payload.get("tape"), _num(payload.get("em_open")))


def score_tape(day: str, tape: object, em_open: float | None = None) -> DayPattern:
    """Score 09:30–16:00 ET. Open and close are the first and last second."""
    prints = _session_prints(day, tape)
    opening = em_open if em_open is not None and em_open > 0 else None
    if opening is None:
        opening = next((item.em for item in prints if item.em is not None), None)
    if opening is None or opening <= 0:
        raise ValueError("opening expected move is missing")

    open_px = prints[0].price
    close_px = prints[-1].price
    high = max(item.price for item in prints)
    low = min(item.price for item in prints)
    span = high - low
    net = close_px - open_px
    trendiness = abs(net) / span if span > 0 else 0.0
    shape, premium_path = _bins(prints, open_px, opening)
    samples = (open_px, *(open_px + value * opening for value in shape))
    travelled = sum(abs(samples[index] - samples[index - 1]) for index in range(1, len(samples)))
    path_efficiency = abs(net) / travelled if travelled > 0 else 0.0
    em_vs_sqrt = _em_vs_sqrt(prints, opening)
    first_em = next((item.em for item in prints if item.em is not None), None)
    trace, premium_trace, sqrt_trace = _traces(prints, open_px, opening, first_em)
    return DayPattern(
        day=day,
        em_open=opening,
        open=open_px,
        high=high,
        low=low,
        close=close_px,
        net_em=net / opening,
        range_em=span / opening,
        max_up_em=(high - open_px) / opening,
        max_down_em=(low - open_px) / opening,
        trendiness=trendiness,
        path_efficiency=path_efficiency,
        flips=_flips(prints, open_px, opening),
        time_outside=_time_outside(prints, open_px, opening),
        em_vs_sqrt=em_vs_sqrt,
        open_impulse_em=shape[0],
        label=_label(span / opening, trendiness),
        premium=_premium(em_vs_sqrt),
        shape=shape,
        premium_path=premium_path,
        trace=trace,
        premium_trace=premium_trace,
        sqrt_trace=sqrt_trace,
    )


def write_fingerprint(pattern: DayPattern, root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"{pattern.day}.json"
    path.write_text(json.dumps(pattern.to_dict(), indent=2) + "\n", encoding="utf-8")
    return path


def write_chart(pattern: DayPattern, root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"{pattern.day}.html"
    path.write_text(render_html(pattern), encoding="utf-8")
    return path


def load_fingerprint(path: Path) -> DayPattern:
    payload = json.loads(path.read_text())
    if not isinstance(payload, dict):
        raise ValueError("fingerprint is not an object")
    return pattern_from_dict(payload)


def load_library(root: Path) -> list[DayPattern]:
    if not root.is_dir():
        return []
    found: list[DayPattern] = []
    for path in sorted(root.glob("*.json")):
        if not _DAY_NAME.fullmatch(path.stem):
            continue
        try:
            found.append(load_fingerprint(path))
        except (OSError, json.JSONDecodeError, ValueError, TypeError) as exc:
            raise ValueError(f"{path}: {exc}") from exc
    return found


def pattern_from_dict(payload: dict) -> DayPattern:
    def need(name: str) -> object:
        if name not in payload:
            raise ValueError(f"fingerprint missing {name}")
        return payload[name]

    em_vs = payload.get("em_vs_sqrt")
    return DayPattern(
        day=str(need("day")),
        em_open=float(need("em_open")),
        open=float(need("open")),
        high=float(need("high")),
        low=float(need("low")),
        close=float(need("close")),
        net_em=float(need("net_em")),
        range_em=float(need("range_em")),
        max_up_em=float(need("max_up_em")),
        max_down_em=float(need("max_down_em")),
        trendiness=float(need("trendiness")),
        path_efficiency=float(need("path_efficiency")),
        flips=int(need("flips")),
        time_outside=float(need("time_outside")),
        em_vs_sqrt=None if em_vs is None else float(em_vs),
        open_impulse_em=float(need("open_impulse_em")),
        label=str(need("label")),
        premium=str(need("premium")),
        shape=tuple(float(value) for value in need("shape")),
        premium_path=tuple(float(value) for value in need("premium_path")),
        gex=None,
    )


def neighbors(target: DayPattern, library: list[DayPattern], limit: int = _NEIGHBORS) -> list[Match]:
    """Rank other days by path correlation and by distance of the scores.

    A one-way selloff can correlate with a round trip that spent the session
    at the lows. Adding the score rank keeps that day from outranking a
    session that was actually the same kind of day.
    """
    others = [item for item in library if item.day != target.day]
    if not others or limit <= 0:
        return []
    rows = [target, *others]
    vectors = _character_vectors(rows)
    ranked: list[Match] = []
    for index, item in enumerate(others, start=1):
        rho = _corr(target.shape, item.shape)
        distance = math.sqrt(sum((left - right) ** 2 for left, right in zip(vectors[0], vectors[index], strict=True)))
        ranked.append(
            Match(
                day=item.day,
                shape=abs(rho),
                mirror=rho < 0,
                character=distance,
                label=item.label,
                premium=item.premium,
            )
        )
    by_shape = sorted(
        range(len(ranked)), key=lambda index: (-ranked[index].shape, ranked[index].character, ranked[index].day)
    )
    by_score = sorted(
        range(len(ranked)), key=lambda index: (ranked[index].character, -ranked[index].shape, ranked[index].day)
    )
    shape_rank = {index: place for place, index in enumerate(by_shape)}
    score_rank = {index: place for place, index in enumerate(by_score)}
    order = sorted(
        range(len(ranked)),
        key=lambda index: (
            shape_rank[index] + score_rank[index],
            -ranked[index].shape,
            ranked[index].character,
            ranked[index].day,
        ),
    )
    return [ranked[index] for index in order[:limit]]


def format_card(pattern: DayPattern) -> str:
    clock = "—" if pattern.em_vs_sqrt is None else f"{pattern.em_vs_sqrt:.2f}"
    return "\n".join(
        (
            f"{pattern.day}  {pattern.label}  premium {pattern.premium}",
            (
                f"open {pattern.open:.2f}  high {pattern.high:.2f}  low {pattern.low:.2f}  "
                f"close {pattern.close:.2f}  em {pattern.em_open:.2f}"
            ),
            (
                f"net {pattern.net_em:+.2f} EM  range {pattern.range_em:.2f} EM  "
                f"up {pattern.max_up_em:+.2f}  down {pattern.max_down_em:+.2f}"
            ),
            (
                f"trendiness {pattern.trendiness:.3f}  path {pattern.path_efficiency:.3f}  "
                f"flips {pattern.flips}  outside {pattern.time_outside:.2f}  "
                f"straddle/clock {clock}  impulse {pattern.open_impulse_em:+.2f}"
            ),
        )
    )


def format_matches(target: DayPattern, matches: list[Match]) -> str:
    if not matches:
        return f"no other days in the library to compare with {target.day}"
    lines = [
        f"nearest to {target.day}  (path and scores together)",
        f"{'day':<12} {'shape':>7} {'mirror':>7} {'character':>10}  label",
    ]
    for item in matches:
        mirror = "yes" if item.mirror else "no"
        lines.append(
            f"{item.day:<12} {item.shape:7.3f} {mirror:>7} {item.character:10.3f}  {item.label}  {item.premium}"
        )
    return "\n".join(lines)


def render_html(pattern: DayPattern) -> str:
    path, premium, clock = _chart_series(pattern)
    top = _svg(
        ((path, "#0f766e", ""),),
        guides=(-2, -1, 0, 1, 2),
        floor=-2,
        ceiling=2,
    )
    bottom_ceiling = max(1.0, max(premium) if premium else 1.0)
    bottom = _svg(
        ((clock, "#a8a29e", "4 4"), (premium, "#1d4ed8", "")),
        guides=(0, 1),
        floor=0,
        ceiling=bottom_ceiling,
    )
    card = escape(format_card(pattern))
    note = (
        "Teal is SPX minus the open, divided by the opening straddle. "
        "Gray lines are 0, ±1, and ±2 expected moves. "
        "Below, blue is the live straddle divided by the open, and gray is pure time decay."
    )
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>SPX EKG {escape(pattern.day)}</title>
<style>
  body {{ font: 14px/1.45 ui-sans-serif, system-ui, sans-serif; margin: 24px; color: #1c1917; background: #fafaf9; }}
  h1 {{ font-size: 20px; margin: 0 0 8px; }}
  pre {{ font: 13px/1.45 ui-monospace, monospace; background: white; border: 1px solid #e7e5e4; padding: 12px 14px; }}
  p {{ max-width: 52rem; color: #44403c; }}
  h2 {{ font-size: 15px; margin: 20px 0 8px; }}
  svg {{ width: min(960px, 100%); height: auto; background: white; border: 1px solid #e7e5e4; }}
</style>
</head>
<body>
<h1>SPX EKG {escape(pattern.day)}</h1>
<pre>{card}</pre>
<p>{note}</p>
<h2>Price path</h2>
{top}
<h2>Straddle versus the clock</h2>
{bottom}
</body>
</html>
"""


def _session_prints(day: str, tape: object) -> list[Print]:
    start = _day_open(day, tape)
    end = start + timedelta(seconds=_SESSION_SECONDS)
    if not isinstance(tape, list):
        raise ValueError("tape is missing")
    prints: list[Print] = []
    for item in tape:
        if not isinstance(item, dict):
            continue
        stamp = item.get("time")
        price = _num(item.get("value"))
        if isinstance(stamp, bool) or not isinstance(stamp, (int, float)) or price is None:
            continue
        when = datetime.fromtimestamp(float(stamp), tz=_ET)
        if when < start or when > end:
            continue
        prints.append(Print((when - start).total_seconds(), price, _positive(item.get("em"))))
    prints.sort(key=lambda item: item.elapsed)
    if not prints:
        raise ValueError("no session prints between 09:30 and 16:00 ET")
    return prints


def _day_open(day: str, tape: object) -> datetime:
    parts = day.split("-")
    if len(parts) == 3:
        try:
            year, month, dom = (int(part) for part in parts)
            return datetime(year, month, dom, 9, 30, tzinfo=_ET)
        except ValueError:
            pass
    if isinstance(tape, list):
        for item in tape:
            if not isinstance(item, dict):
                continue
            stamp = item.get("time")
            if isinstance(stamp, bool) or not isinstance(stamp, (int, float)):
                continue
            when = datetime.fromtimestamp(float(stamp), tz=_ET)
            return when.replace(hour=9, minute=30, second=0, microsecond=0)
    raise ValueError("session day is missing")


def _bins(prints: list[Print], open_px: float, em_open: float) -> tuple[tuple[float, ...], tuple[float, ...]]:
    shape: list[float] = []
    ratios: list[float | None] = []
    for index in range(_BINS):
        limit = (index + 1) * _BIN_SECONDS
        price = open_px
        em: float | None = None
        for item in prints:
            if item.elapsed > limit:
                break
            price = item.price
            if item.em is not None:
                em = item.em
        shape.append((price - open_px) / em_open)
        ratios.append(None if em is None else em / em_open)
    return tuple(shape), tuple(_fill(ratios))


def _fill(ratios: list[float | None]) -> list[float]:
    first = next((value for value in ratios if value is not None), 0.0)
    filled: list[float] = []
    seen = first
    for value in ratios:
        if value is None:
            filled.append(seen)
            continue
        seen = value
        filled.append(value)
    return filled


def _em_vs_sqrt(prints: list[Print], em_open: float) -> float | None:
    """Mean straddle versus √(time left). The last minute is left out so the ratio stays finite."""
    ratios: list[float] = []
    for item in prints:
        left = _SESSION_SECONDS - item.elapsed
        if left < 60 or item.em is None:
            continue
        fair = em_open * math.sqrt(left / _SESSION_SECONDS)
        if fair <= 0:
            continue
        ratios.append(item.em / fair)
    if not ratios:
        return None
    return sum(ratios) / len(ratios)


def _flips(prints: list[Print], open_px: float, em_open: float) -> int:
    band = _FLIP_BAND * em_open
    side = 0
    flips = 0
    for item in prints:
        dev = item.price - open_px
        if dev > band:
            if side < 0:
                flips += 1
            side = 1
        elif dev < -band:
            if side > 0:
                flips += 1
            side = -1
    return flips


def _time_outside(prints: list[Print], open_px: float, em_open: float) -> float:
    outside = 0.0
    total = 0.0
    for index, item in enumerate(prints):
        nxt = prints[index + 1].elapsed if index + 1 < len(prints) else item.elapsed + 1
        dur = max(0.0, nxt - item.elapsed)
        total += dur
        if abs(item.price - open_px) > em_open:
            outside += dur
    if total <= 0:
        return 0.0
    return outside / total


def _traces(
    prints: list[Print],
    open_px: float,
    em_open: float,
    first_em: float | None,
) -> tuple[tuple[float, ...], tuple[float, ...], tuple[float, ...]]:
    path: list[float] = []
    premium: list[float] = []
    clock: list[float] = []
    for minute in range(_SESSION_MINUTES + 1):
        limit = minute * 60
        price = _asof_price(prints, limit, open_px)
        em = _asof_em(prints, limit, first_em)
        path.append((price - open_px) / em_open)
        premium.append(0.0 if em is None else em / em_open)
        clock.append(math.sqrt(max(_SESSION_MINUTES - minute, 0) / _SESSION_MINUTES))
    return tuple(path), tuple(premium), tuple(clock)


def _asof_price(prints: list[Print], limit: float, fallback: float) -> float:
    price = fallback
    for item in prints:
        if item.elapsed > limit:
            break
        price = item.price
    return price


def _asof_em(prints: list[Print], limit: float, fallback: float | None) -> float | None:
    em = fallback
    for item in prints:
        if item.elapsed > limit:
            break
        if item.em is not None:
            em = item.em
    return em


def _label(range_em: float, trendiness: float) -> str:
    if range_em < _QUIET_RANGE:
        return "quiet"
    if trendiness >= _TREND:
        return "trend"
    return "chop"


def _premium(em_vs_sqrt: float | None) -> str:
    if em_vs_sqrt is None:
        return "unknown"
    if em_vs_sqrt >= 1:
        return "rich"
    return "cheap"


def _character_vectors(rows: list[DayPattern]) -> list[tuple[float, ...]]:
    columns: list[list[float]] = []
    for name in _FEATURES:
        raw = [_feature(item, name) for item in rows]
        known = [value for value in raw if value is not None]
        mean = sum(known) / len(known) if known else 0.0
        filled = [mean if value is None else value for value in raw]
        center = sum(filled) / len(filled)
        variance = sum((value - center) ** 2 for value in filled) / len(filled)
        std = math.sqrt(variance)
        if std == 0:
            columns.append([0.0 for _ in filled])
        else:
            columns.append([(value - center) / std for value in filled])
    return [tuple(column[index] for column in columns) for index in range(len(rows))]


def _feature(pattern: DayPattern, name: str) -> float | None:
    if name == "em_vs_sqrt":
        return pattern.em_vs_sqrt
    value = getattr(pattern, name)
    return float(value)


def _corr(left: tuple[float, ...], right: tuple[float, ...]) -> float:
    if len(left) != len(right) or len(left) < 2:
        return 0.0
    count = len(left)
    mean_left = sum(left) / count
    mean_right = sum(right) / count
    var_left = sum((value - mean_left) ** 2 for value in left)
    var_right = sum((value - mean_right) ** 2 for value in right)
    if var_left <= 0 or var_right <= 0:
        return 0.0
    cov = sum((a - mean_left) * (b - mean_right) for a, b in zip(left, right, strict=True))
    return cov / math.sqrt(var_left * var_right)


def _chart_series(pattern: DayPattern) -> tuple[tuple[float, ...], tuple[float, ...], tuple[float, ...]]:
    if pattern.trace:
        premium = pattern.premium_trace or tuple(0.0 for _ in pattern.trace)
        clock = pattern.sqrt_trace or tuple(0.0 for _ in pattern.trace)
        return pattern.trace, premium, pattern.sqrt_trace or clock
    path = (0.0, *pattern.shape)
    bins = pattern.premium_path or tuple(0.0 for _ in pattern.shape)
    premium = (bins[0] if bins else 0.0, *bins)
    clock = tuple(math.sqrt(max(_SESSION_MINUTES - index * 5, 0) / _SESSION_MINUTES) for index in range(len(path)))
    return path, premium, clock


def _svg(
    lines: tuple[tuple[tuple[float, ...], str, str], ...],
    *,
    guides: tuple[float, ...],
    floor: float,
    ceiling: float,
) -> str:
    width = 920
    height = 280
    pad_l, pad_r, pad_t, pad_b = 48, 16, 12, 28
    values = [value for series, _, _ in lines for value in series]
    lo = min(floor, min(values) if values else floor)
    hi = max(ceiling, max(values) if values else ceiling)
    if math.isclose(lo, hi):
        lo -= 1
        hi += 1
    pad = (hi - lo) * 0.06
    lo -= pad
    hi += pad
    count = max((len(series) for series, _, _ in lines), default=1)

    def x_of(index: int) -> float:
        if count <= 1:
            return pad_l
        return pad_l + (width - pad_l - pad_r) * index / (count - 1)

    def y_of(value: float) -> float:
        return pad_t + (height - pad_t - pad_b) * (1 - (value - lo) / (hi - lo))

    parts = [
        f'<svg viewBox="0 0 {width} {height}" role="img">',
    ]
    for guide in guides:
        if guide < lo or guide > hi:
            continue
        y = y_of(guide)
        parts.append(
            f'<line x1="{pad_l}" y1="{y:.1f}" x2="{width - pad_r}" y2="{y:.1f}" stroke="#e7e5e4" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="{pad_l - 8}" y="{y + 4:.1f}" text-anchor="end" font-size="11" fill="#57534e">{_tick(guide)}</text>'
        )
    for series, color, dash in lines:
        if len(series) < 2:
            continue
        points = " ".join(f"{x_of(index):.1f},{y_of(value):.1f}" for index, value in enumerate(series))
        extra = f' stroke-dasharray="{dash}"' if dash else ""
        parts.append(f'<polyline fill="none" stroke="{color}" stroke-width="1.6"{extra} points="{points}"/>')
    last = count - 1
    for minute, text in ((0, "9:30"), (90, "11:00"), (180, "12:30"), (270, "14:00"), (360, "15:30"), (390, "16:00")):
        index = 0 if last <= 0 else round(minute / _SESSION_MINUTES * last)
        parts.append(
            f'<text x="{x_of(index):.1f}" y="{height - 8}" text-anchor="middle" font-size="11" fill="#57534e">{text}</text>'
        )
    parts.append("</svg>")
    return "\n".join(parts)


def _tick(value: float) -> str:
    if math.isclose(value, round(value)):
        return str(int(round(value)))
    return f"{value:.1f}"


def _num(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value != value:
        return None
    return float(value)


def _positive(value: object) -> float | None:
    number = _num(value)
    if number is None or number <= 0:
        return None
    return number


def _round(value: float, digits: int) -> float:
    return round(float(value), digits)
