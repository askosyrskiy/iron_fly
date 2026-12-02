import json
import math
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from iron_fly.day_pattern import (
    format_matches,
    neighbors,
    render_html,
    score_payload,
    score_tape,
    write_fingerprint,
)

_ET = ZoneInfo("America/New_York")
_SESSION = 390 * 60


def _open(day: str) -> datetime:
    year, month, dom = (int(part) for part in day.split("-"))
    return datetime(year, month, dom, 9, 30, tzinfo=_ET)


def _point(offset: int, price: float, em_open: float, day: str = "2026-11-25") -> dict:
    left = max(_SESSION - offset, 60)
    when = _open(day) + timedelta(seconds=offset)
    return {
        "time": int(when.timestamp()),
        "value": price,
        "em": em_open * math.sqrt(left / _SESSION),
    }


def _line(start: float, end: float, em_open: float, day: str = "2026-11-25") -> list[dict]:
    points = []
    for step in range(79):
        offset = step * 300
        price = start + (end - start) * (offset / _SESSION)
        points.append(_point(offset, price, em_open, day))
    late = _open(day) + timedelta(hours=6, minutes=40)
    points.append({"time": int(late.timestamp()), "value": 9999.0, "em": 1.0})
    return points


def _round_trip(em_open: float = 20.0, day: str = "2026-11-25") -> list[dict]:
    anchors = (
        (0, 100.0),
        (300, 160.0),
        (600, 100.0),
        (900, 40.0),
        (1200, 100.0),
        (1500, 160.0),
        (1800, 40.0),
        (2100, 100.0),
        (_SESSION, 100.0),
    )
    return [_point(offset, price, em_open, day) for offset, price in anchors]


def test_straight_drift_is_a_trend():
    pattern = score_tape("2026-11-25", _line(100, 200, 50), em_open=50)
    assert pattern.open == pytest.approx(100)
    assert pattern.close == pytest.approx(200)
    assert pattern.high == pytest.approx(200)
    assert pattern.low == pytest.approx(100)
    assert pattern.trendiness == pytest.approx(1)
    assert pattern.path_efficiency == pytest.approx(1)
    assert pattern.range_em == pytest.approx(2)
    assert pattern.flips == 0
    assert pattern.label == "trend"
    assert pattern.em_vs_sqrt == pytest.approx(1)
    assert pattern.premium == "rich"
    assert len(pattern.shape) == 78
    assert len(pattern.premium_path) == 78
    assert pattern.open_impulse_em == pytest.approx(pattern.shape[0])
    assert pattern.to_dict()["gex"] is None


def test_round_trip_is_chop_with_flips():
    pattern = score_tape("2026-11-25", _round_trip(), em_open=20)
    assert pattern.open == pytest.approx(100)
    assert pattern.close == pytest.approx(100)
    assert pattern.trendiness == pytest.approx(0)
    assert pattern.path_efficiency == pytest.approx(0)
    assert pattern.flips >= 2
    assert pattern.label == "chop"


def test_first_second_is_the_open_when_the_opening_minute_crashes():
    tape = [
        _point(1, 200, 50),
        _point(59, 100, 50),
        _point(300, 110, 50),
        _point(_SESSION, 190, 50),
    ]
    pattern = score_tape("2026-11-25", tape, em_open=50)
    assert pattern.open == pytest.approx(200)
    assert pattern.low == pytest.approx(100)
    assert pattern.close == pytest.approx(190)
    assert pattern.net_em == pytest.approx((190 - 200) / 50)
    assert pattern.open_impulse_em == pytest.approx((110 - 200) / 50)
    assert pattern.shape[0] == pytest.approx(pattern.open_impulse_em)


def test_file_em_open_is_the_band():
    payload = {"day": "2026-11-25", "em_open": 40, "tape": _line(100, 140, 10)}
    pattern = score_payload(payload)
    assert pattern.em_open == pytest.approx(40)
    assert pattern.range_em == pytest.approx(1)
    assert pattern.label == "trend"


def test_mirror_path_ranks_ahead_of_a_chop_day():
    up = score_tape("2026-01-05", _line(100, 200, 50, day="2026-01-05"), em_open=50)
    down = score_tape("2026-01-06", _line(200, 100, 50, day="2026-01-06"), em_open=50)
    chop = score_tape("2026-01-07", _round_trip(day="2026-01-07"), em_open=20)
    matches = neighbors(up, [up, down, chop])
    assert matches[0].day == "2026-01-06"
    assert matches[0].mirror
    assert matches[0].shape == pytest.approx(1)
    assert matches[1].day == "2026-01-07"
    assert matches[0].shape > matches[1].shape
    text = format_matches(up, matches)
    assert "2026-01-06" in text
    assert "mirror" in text


def test_fingerprint_round_trip(tmp_path):
    pattern = score_tape("2026-11-25", _line(100, 200, 50), em_open=50)
    path = write_fingerprint(pattern, tmp_path)
    stored = json.loads(path.read_text())
    assert stored["day"] == "2026-11-25"
    assert stored["gex"] is None
    assert len(stored["shape"]) == 78
    html = render_html(pattern)
    assert "<svg" in html
    assert "2026-11-25" in html
    assert "9999" not in html
