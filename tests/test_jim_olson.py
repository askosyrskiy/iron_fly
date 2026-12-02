"""Jim Olson's open fly: nearest strike, $1.50 through a cushion, breakeven stop."""

from iron_fly.jim_olson import (
    Quote,
    breakevens,
    choose_wings,
    nearest_strike,
    package_quote,
    settlement_debit,
    simulate,
    usable,
)


def _market(mid: float, spread: float = 0.40) -> Quote:
    half = spread / 2
    return Quote(round(mid - half, 2), mid, round(mid + half, 2))


def _quoted(mids: dict[int, float], wings: int = 60, strike: float = 3150):
    def quote_at(stamp: int, got_strike: float, got_wings: int) -> Quote | None:
        if got_wings != wings or got_strike != strike or stamp not in mids:
            return None
        return _market(mids[stamp])

    return quote_at


def test_nearest_strike_and_the_june_breakevens():
    assert nearest_strike(3150.47) == 3150
    assert nearest_strike(3102.50) == 3100
    assert breakevens(3150, 20.85) == (3129.15, 3170.85)
    assert settlement_debit(3160, 3150, 60) == 10
    assert settlement_debit(3220, 3150, 60) == 60


def test_broken_wing_steps_down_and_a_tight_wide_market_stays():
    assert usable(Quote(42.80, 45.45, 48.10))
    assert not usable(Quote(11.80, 21.75, 31.70))
    assert not usable(Quote(-6.80, 9.20, 25.20))
    assert choose_wings({60: Quote(11.80, 21.75, 31.70), 55: _market(23.02)}, 60) == 55
    assert choose_wings({60: _market(28.07), 50: _market(26.52)}, 60) == 60


def test_package_quote_is_the_credit_market():
    quote = package_quote((10, 12), (8, 10), (0.4, 0.6), (0.3, 0.5))
    assert quote is not None
    assert quote.bid == 16.9
    assert quote.mid == 19.1
    assert quote.ask == 21.3


def test_profit_waits_until_the_mid_is_through_the_limit():
    # 20.85 credit, buy at 19.35, and 19.20 is only 0.15 through.
    spots = [(100, 3150.47), (101, 3151.0), (102, 3150.2), (200, 3150.0)]
    trades = simulate(
        spots,
        _quoted({100: 20.85, 101: 19.20, 102: 19.15, 200: 19.15}),
        entry=100,
        deadline=120,
        settle=200,
        wings=60,
        target=1.50,
        cushion=0.20,
    )
    assert len(trades) == 1
    assert trades[0].reason == "target"
    assert trades[0].closed == 102
    assert trades[0].debit == 19.35
    assert trades[0].points == 1.50
    assert trades[0].strike == 3150


def test_stop_pays_the_ask_and_opens_one_more_fly():
    def quote_at(stamp: int, strike: float, wings: int) -> Quote | None:
        if wings != 60:
            return None
        if strike == 100 and stamp <= 1002:
            return Quote(9.8, 10.0, 14.0) if stamp == 1002 else _market(10.0)
        if strike == 110 and stamp >= 1003:
            return _market(8.0 if stamp < 1004 else 5.80)
        return None

    spots = [(1000, 100.0), (1001, 100.0), (1002, 110.0), (1003, 112.0), (1004, 112.0), (1005, 112.0)]
    trades = simulate(
        spots,
        quote_at,
        entry=1000,
        deadline=1010,
        settle=2000,
        wings=60,
        target=1.50,
        cushion=0.20,
    )
    assert [trade.reason for trade in trades] == ["stop", "target"]
    assert trades[0].debit == 14.0
    assert trades[0].points == -4.0
    assert trades[1].strike == 110
    assert trades[1].credit == 8.0
    assert trades[1].debit == 6.50
    assert trades[1].points == 1.50


def test_a_target_does_not_reenter_and_the_close_ignores_the_after_hours_print():
    spots = [(100, 100.0), (150, 103.0), (250, 180.0)]
    trades = simulate(
        spots,
        _quoted({100: 10.0, 150: 10.0, 250: 10.0}, strike=100),
        entry=100,
        deadline=120,
        settle=200,
        wings=60,
        target=1.50,
        cushion=0.20,
    )
    assert len(trades) == 1
    assert trades[0].reason == "settle"
    assert trades[0].closed == 150
    assert trades[0].debit == 3
    assert trades[0].points == 7

    stopped = simulate(
        [(100, 100.0)],
        _quoted({100: 10.0}, strike=100),
        entry=100,
        deadline=120,
        settle=200,
        wings=60,
        target=1.50,
        cushion=0.20,
    )
    assert stopped == []
