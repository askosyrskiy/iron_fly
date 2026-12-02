"""Daily backtest lines include the session open EM and the EM at each fly open."""

from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from iron_fly.backtest import (
    _MONEY_WIDTH,
    DayResult,
    _days,
    _dollar_amount,
    _excluded_file_dates,
    _month_lines,
    _pnl_extremes,
    _range_text,
    _report,
    _summary_header,
    _summary_line,
)
from iron_fly.desk import _path_pnl
from iron_fly.strategy.book import FlyBook, OpenFly

_ET = ZoneInfo("America/New_York")


def test_report_prints_open_em_and_the_reading_at_each_fly_open():
    first = datetime(2026, 9, 8, 15, 40, 2, tzinfo=_ET)
    second = datetime(2026, 9, 8, 15, 42, 10, tzinfo=_ET)
    tape = [
        {"time": int(datetime(2026, 9, 8, 9, 30, 2, tzinfo=_ET).timestamp()), "em": 19.12, "pct": 83.5},
        {"time": int(first.timestamp()), "em": 5.82, "pct": 25.4},
        {"time": int(second.timestamp()), "em": 5.5, "pct": 24.0},
    ]
    frame = {
        "em_open": 22.9,
        "pnl": -9.18,
        "flies": [
            {
                "time_open": "15:40",
                "time_close": "15:50",
                "strike": 7685,
                "wings": 20,
                "status": "closed",
                "sto": 5.45,
                "pnl": -3.89,
                "sales": [{"right": "call", "strike": 7705, "bid": 1.05}],
            },
            {
                "time_open": "15:42",
                "time_close": "15:54",
                "strike": 7680,
                "wings": 20,
                "status": "closed",
                "sto": 5.80,
                "pnl": -3.75,
            },
        ],
    }
    text = _report(
        first.date(),
        "Desk auto",
        frame,
        settled=True,
        tape=tape,
        opened=[first, second],
    )
    assert text.splitlines()[0].endswith("open EM 22.9")
    assert "em   5.82  em%  25.4  pnl -389" in text
    assert "sold call" not in text.split("Events")[0]
    assert "em    5.5  em%    24  pnl -375" in text


def test_report_prints_events_after_the_blotter():
    when = datetime(2026, 10, 22, 15, 48, tzinfo=_ET)
    text = _report(
        when.date(),
        "Desk auto",
        {"em_open": 20.0, "pnl": 1.0, "flies": []},
        settled=True,
        events=[
            {"at": when.isoformat(), "text": "Opened fly 7665 (7645/7665/7685) at 21.75"},
            {"at": when.isoformat(), "text": "Closed straddle 7665"},
            {"at": when.isoformat(), "text": "Parked longs 7645 7685"},
            {"at": when.isoformat(), "text": "Rolled long call 7660 1.20 → 7685"},
        ],
    )
    assert text.index("P&L") < text.index("Events")
    assert "15:48:00 Opened fly 7665 (7645/7665/7685) at 21.75" in text
    assert "15:48:00 Closed straddle 7665" in text
    assert "15:48:00 Parked longs 7645 7685" in text
    assert "15:48:00 Rolled long call 7660 1.20 → 7685" in text


def test_report_prints_the_session_pnl_low_and_high():
    when = datetime(2026, 10, 22, 15, 48, tzinfo=_ET)
    text = _report(
        when.date(),
        "Desk auto",
        {"em_open": 20.0, "pnl": 1.0, "flies": []},
        settled=True,
        pnl_span="min -480 at 10:52:24  max +2,100 at 15:12:01",
    )
    assert "P&L +100  min -480 at 10:52:24  max +2,100 at 15:12:01" in text


class _Quotes:
    def combo(self, strike, wings, call_wings=None):
        return {7400.0: 30.0, 7380.0: 8.0}[float(strike)]

    def mid(self, strike, right):
        return 0.4


def test_path_pnl_marks_open_flies_and_keeps_closed_nets():
    book = FlyBook()
    book.flies = [
        OpenFly(7400, 36.0, 50, datetime(2026, 11, 6, 10, 39, tzinfo=_ET)),
        OpenFly(
            7380,
            6.0,
            20,
            datetime(2026, 11, 6, 15, 53, tzinfo=_ET),
            status="closed",
            close_debit=4.0,
            closed_at=datetime(2026, 11, 6, 15, 58, tzinfo=_ET),
        ),
    ]
    when = datetime(2026, 11, 6, 15, 30, tzinfo=_ET)
    # Open fly is credit 36 minus mark 30. Closed fly keeps credit 6 minus debit 4.
    assert _path_pnl(book, _Quotes(), [], 0.0, when, None) == 8.0


def _day(
    day: date,
    pnl: float | None,
    *,
    lo: float | None = None,
    hi: float | None = None,
    em_open: float | None = None,
    em: float | None = None,
    em_pct: float | None = None,
) -> DayResult:
    low_at = datetime(day.year, day.month, day.day, 10, 52, 24, tzinfo=_ET)
    high_at = datetime(day.year, day.month, day.day, 15, 12, 1, tzinfo=_ET)
    return DayResult(
        day,
        "",
        pnl,
        em_open,
        em,
        em_pct,
        pnl_lo=lo,
        pnl_lo_at=low_at if lo is not None else None,
        pnl_hi=hi,
        pnl_hi_at=high_at if hi is not None else None,
    )


def test_summary_table_keeps_pnl_min_and_max_in_fixed_columns():
    small = _day(date(2026, 9, 18), -6.23, lo=-6.75, hi=11.45, em_open=27, em=21.6, em_pct=80)
    wide = _day(date(2026, 11, 20), -65.81, lo=-68.55, hi=3.4, em_open=88.75, em=71.45, em_pct=80.5)
    blank = _day(date(2026, 11, 27), None)
    header = _summary_header()
    lines = [header, _summary_line(small), _summary_line(wide), _summary_line(blank)]
    pnl_at = 12
    min_at = pnl_at + _MONEY_WIDTH + 2
    clock_at = min_at + _MONEY_WIDTH + 2
    max_at = clock_at + 8 + 2
    for line in lines:
        assert line[pnl_at : pnl_at + _MONEY_WIDTH].strip() in {"pnl", "-623", "-6,581", "—"}
        assert line[min_at - 2 : min_at] == "  "
        assert line[max_at - 2 : max_at] == "  "
        assert line[clock_at : clock_at + 8] in {"at      ", "10:52:24", "—       "}
    assert _summary_line(small) == (
        "2026-09-18       -623       -675  10:52:24     +1,145  15:12:01        27    21.6     80"
    )
    assert _summary_line(wide) == (
        "2026-11-20     -6,581     -6,855  10:52:24       +340  15:12:01     88.75   71.45   80.5"
    )


def test_month_lines_sum_each_month_under_the_same_pnl_column():
    days = [
        _day(date(2026, 9, 18), -6.23),
        _day(date(2026, 9, 21), -17.44),
        _day(date(2026, 10, 1), 0.45),
        _day(date(2026, 10, 2), None),
    ]
    groups: dict[tuple[int, int], list[int]] = {}
    for item in days:
        amount = _dollar_amount(item.pnl)
        if amount is not None:
            groups.setdefault((item.day.year, item.day.month), []).append(amount)
    lines = _month_lines(groups)
    assert lines == [
        "",
        "By month",
        "2026-09        -2,367    2 days",
        "2026-10           +45    1 day ",
    ]
    daily = _summary_line(days[0])
    pnl_at = 12
    assert lines[2][pnl_at : pnl_at + _MONEY_WIDTH].strip() == "-2,367"
    assert daily[pnl_at : pnl_at + _MONEY_WIDTH].strip() == "-623"
    assert sum(groups[(2026, 9)]) == -623 + _dollar_amount(-17.44)
    assert sum(groups[(2026, 10)]) == _dollar_amount(0.45)


def test_excluded_dates_file_drops_those_sessions_and_unions_with_skip(tmp_path):
    replay = tmp_path / "replay"
    replay.mkdir()
    for day in ("2026-10-13", "2026-10-14", "2026-10-15", "2026-10-16"):
        (replay / f"{day}.json").write_text("{}")
    excluded = tmp_path / "excluded_dates.txt"
    excluded.write_text("# half days\n\n2026-10-14\n2026-10-16, 2026-11-27\n")
    assert _excluded_file_dates(excluded) == {
        date(2026, 10, 14),
        date(2026, 10, 16),
        date(2026, 11, 27),
    }
    kept = _days("", [], 4, replay, excluded=excluded)
    assert kept == [date(2026, 10, 13), date(2026, 10, 15)]
    kept = _days("", [], 4, replay, skip="2026-10-15", excluded=excluded)
    assert kept == [date(2026, 10, 13)]
    assert _excluded_file_dates(tmp_path / "missing.txt") == set()


def test_excluded_dates_file_rejects_a_bad_token(tmp_path):
    path = tmp_path / "excluded_dates.txt"
    path.write_text("2026-10-14\nnot-a-day\n")
    with pytest.raises(ValueError, match="excluded_dates.txt dates must be YYYY-MM-DD"):
        _excluded_file_dates(path)


def test_repo_excluded_dates_file_parses():
    found = _excluded_file_dates()
    assert date(2026, 9, 30) in found
    assert date(2026, 11, 27) in found


def test_extremes_keep_the_first_time_the_low_and_high_printed():
    low = datetime(2026, 11, 6, 10, 52, 24, tzinfo=_ET)
    again = datetime(2026, 11, 6, 12, 1, tzinfo=_ET)
    high = datetime(2026, 11, 6, 15, 12, 1, tzinfo=_ET)
    path = [(low, -4.8), (again, -4.8), (high, 21.0), (datetime(2026, 11, 6, 16, 0, 1, tzinfo=_ET), 6.0)]
    assert _pnl_extremes(path) == (-4.8, low, 21.0, high)
    assert _range_text(*_pnl_extremes(path)) == "min -480 at 10:52:24  max +2,100 at 15:12:01"
