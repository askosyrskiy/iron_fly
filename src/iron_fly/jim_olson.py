"""Jim Olson's 0DTE iron fly, replayed off a spot tape and a chain quote.

The written plan sells the at-the-money fly in the first minute, works a buy
at the credit minus $1.50, and stops when SPX crosses either breakeven. A stop
opens one more fly at the new price. The half-off, the 11:00 flatten, and the
"tighten it when tested" notes are judgment calls and are not in this test.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass

from iron_fly.domain.market import mid

MIN_WINGS = 20
Leg = tuple[float | None, float | None]
QuoteAt = Callable[[int, float, int], "Quote | None"]


@dataclass(frozen=True)
class Quote:
    """Credit bid, mid, and ask of the four-leg fly."""

    bid: float | None
    mid: float | None
    ask: float | None


@dataclass(frozen=True)
class Trade:
    opened: int
    spot: float
    strike: float
    wings: int
    credit: float
    lower: float
    upper: float
    closed: int
    reason: str
    debit: float

    @property
    def points(self) -> float:
        return round(self.credit - self.debit, 2)


def nearest_strike(spot: float) -> float:
    """Nearest listed strike. SPX 0DTE strikes are 5 points apart."""
    return float(5 * round(spot / 5))


def breakevens(strike: float, credit: float) -> tuple[float, float]:
    """Stock prices where the credit is gone. His stop lines."""
    return round(strike - credit, 2), round(strike + credit, 2)


def settlement_debit(spot: float, strike: float, wings: int) -> float:
    """What the fly is worth at the cash close. The wing caps it."""
    return round(min(abs(spot - strike), float(wings)), 2)


def usable(quote: Quote) -> bool:
    """A market he could leave a mid order in.

    A negative bid cannot be sold for a credit. A spread wider than a quarter
    of the mid (and wider than $2) is a broken wing, not a price.
    """
    if quote.bid is None or quote.mid is None or quote.ask is None:
        return False
    if quote.bid <= 0 or quote.mid <= 0 or quote.ask < quote.bid:
        return False
    return (quote.ask - quote.bid) <= max(2.0, 0.25 * quote.mid)


def choose_wings(quotes: Mapping[int, Quote | None], cap: int) -> int | None:
    """Widest usable width at or under ``cap``, stepping down by 5."""
    width = cap - (cap % 5)
    while width >= MIN_WINGS:
        quote = quotes.get(width)
        if quote is not None and usable(quote):
            return width
        width -= 5
    return None


def package_quote(short_call: Leg, short_put: Leg, long_call: Leg, long_put: Leg) -> Quote | None:
    """Credit bid, mid, and ask. Bid sells the body and lifts the wings."""
    marks: list[float] = []
    for bid, ask in (short_call, short_put, long_call, long_put):
        price = mid(bid, ask)
        if price is None:
            return None
        marks.append(price)
    body_call, body_put, wing_call, wing_put = marks
    return Quote(
        round(float(short_call[0]) + float(short_put[0]) - float(long_call[1]) - float(long_put[1]), 2),
        round(body_call + body_put - wing_call - wing_put, 2),
        round(float(short_call[1]) + float(short_put[1]) - float(long_call[0]) - float(long_put[0]), 2),
    )


def simulate(
    spots: list[tuple[int, float]],
    quote_at: QuoteAt,
    *,
    entry: int,
    deadline: int,
    settle: int,
    wings: int,
    target: float,
    cushion: float,
) -> list[Trade]:
    """Open in ``[entry, deadline]``, then manage through ``settle``.

    The profit order is the credit minus ``target``. It counts as filled only
    once the mid has traded ``cushion`` through that limit, and the fill is the
    limit. A breakeven cross pays the ask. One stop may open a second fly.
    """
    first = _open_between(spots, quote_at, entry, deadline, settle, wings)
    if first is None:
        return []
    done = _manage(first, spots, quote_at, target=target, cushion=cushion, settle=settle)
    trades = [done]
    if done.reason != "stop":
        return trades
    second = _open_between(spots, quote_at, done.closed + 1, settle, settle, wings)
    if second is None:
        return trades
    trades.append(_manage(second, spots, quote_at, target=target, cushion=cushion, settle=settle))
    return trades


@dataclass(frozen=True)
class _Open:
    opened: int
    spot: float
    strike: float
    wings: int
    credit: float
    lower: float
    upper: float


def _open_between(
    spots: list[tuple[int, float]],
    quote_at: QuoteAt,
    start: int,
    end: int,
    settle: int,
    cap: int,
) -> _Open | None:
    last = _last_tradable(spots, settle)
    for stamp, spot in spots:
        if stamp < start:
            continue
        if stamp > end or stamp > last:
            return None
        strike = nearest_strike(spot)
        chosen, quote = _widest(quote_at, stamp, strike, cap)
        if chosen is None or quote is None or quote.mid is None:
            continue
        lower, upper = breakevens(strike, quote.mid)
        return _Open(stamp, spot, strike, chosen, quote.mid, lower, upper)
    return None


def _last_tradable(spots: list[tuple[int, float]], settle: int) -> int:
    """Last stamp that still has a later print at or before the close."""
    last = -1
    previous = -1
    for stamp, _spot in spots:
        if stamp > settle:
            break
        last = previous
        previous = stamp
    return last


def _widest(quote_at: QuoteAt, stamp: int, strike: float, cap: int) -> tuple[int | None, Quote | None]:
    quotes: dict[int, Quote | None] = {}
    width = cap - (cap % 5)
    while width >= MIN_WINGS:
        quotes[width] = quote_at(stamp, strike, width)
        width -= 5
    chosen = choose_wings(quotes, cap)
    if chosen is None:
        return None, None
    return chosen, quotes[chosen]


def _manage(
    fly: _Open,
    spots: list[tuple[int, float]],
    quote_at: QuoteAt,
    *,
    target: float,
    cushion: float,
    settle: int,
) -> Trade:
    limit = round(fly.credit - target, 2)
    trigger = int(round((limit - cushion) * 100))
    last_mid = fly.credit
    held_stamp = fly.opened
    held_spot = fly.spot
    for stamp, spot in spots:
        if stamp <= fly.opened:
            continue
        if stamp > settle:
            break
        held_stamp = stamp
        held_spot = spot
        quote = quote_at(stamp, fly.strike, fly.wings)
        if quote is not None and quote.mid is not None:
            last_mid = quote.mid
        if spot <= fly.lower or spot >= fly.upper:
            return _trade(fly, stamp, "stop", _stop_debit(quote, last_mid))
        if quote is not None and quote.mid is not None and int(round(quote.mid * 100)) <= trigger:
            return _trade(fly, stamp, "target", limit)
    return _trade(fly, held_stamp, "settle", settlement_debit(held_spot, fly.strike, fly.wings))


def _stop_debit(quote: Quote | None, last_mid: float) -> float:
    """A market buy. Pay the ask. Fall back to the last mid when the ask is missing."""
    if quote is not None and quote.ask is not None:
        return round(quote.ask, 2)
    return round(last_mid, 2)


def _trade(fly: _Open, closed: int, reason: str, debit: float) -> Trade:
    return Trade(
        fly.opened,
        fly.spot,
        fly.strike,
        fly.wings,
        fly.credit,
        fly.lower,
        fly.upper,
        closed,
        reason,
        round(debit, 2),
    )
