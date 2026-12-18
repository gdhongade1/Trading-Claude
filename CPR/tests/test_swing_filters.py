"""The trimming rules: freshness, support quality, liquidity, sector cap.

Built from hand-made Hits rather than from bars, because what is under test is
the ranking and cutting, not the detection that produced the rows.
"""

from __future__ import annotations

from datetime import date, datetime

from cprscan.bars import IST, Bar
from cprscan.indicator import cpr_from
from cprscan.swing import (
    F_BELOW200,
    F_FULL,
    F_PULLBACK,
    F_SQUEEZE,
    Hit,
    SwingParams,
    _only_fresh,
    _rank_and_trim,
)

SMAS = {20: 90.0, 50: 80.0, 200: 70.0}


def a_bar(close: float = 100.0) -> Bar:
    return Bar(ts=datetime(2026, 12, 2, 15, 30, tzinfo=IST),
               open=close, high=close, low=close, close=close, volume=1000.0)


def a_cpr() -> object:
    return cpr_from(Bar(ts=datetime(2026, 11, 23, 15, 30, tzinfo=IST),
                        open=95.0, high=99.0, low=91.0, close=95.0,
                        volume=1000.0))


def hit(symbol: str, *, sessions: int | None = 0, clear: float = 0.5,
        to_slow: float | None = None, level_name: str | None = None,
        ratio_parts: tuple[float, float] | None = None,
        sector: str = "Tech") -> Hit:
    """`clear` is how far past the barrier; to_barrier_pct is its negative."""
    exc, frm = ratio_parts or (None, None)
    return Hit(symbol=symbol, side="long", bar=a_bar(), weekly=a_cpr(),
               smas=dict(SMAS), barrier=99.0, barrier_name="weekly TC",
               to_barrier_pct=-clear, sessions_since_cross=sessions,
               to_slow_pct=to_slow, level_name=level_name,
               excursion_pct=exc, from_level_pct=frm, sector=sector)


# --- freshness ------------------------------------------------------------- #

def test_only_fresh_keeps_todays_and_yesterdays_breakouts():
    rows = [hit("TODAY", sessions=0), hit("YESTERDAY", sessions=1),
            hit("TWO_DAYS", sessions=2)]
    assert [h.symbol for h in _only_fresh(rows, 1)] == ["TODAY", "YESTERDAY"]


def test_fresh_sessions_zero_means_today_only_not_off():
    """0 is a real setting, so it cannot double as the off switch."""
    rows = [hit("TODAY", sessions=0), hit("YESTERDAY", sessions=1)]
    assert [h.symbol for h in _only_fresh(rows, 0)] == ["TODAY"]


def test_an_undated_crossing_is_dropped_not_kept():
    """None means "already beyond the barrier before the lookback began" -
    the oldest case there is. Keeping it would admit exactly the rows the
    filter exists to remove."""
    rows = [hit("FRESH", sessions=1), hit("ANCIENT", sessions=None)]
    assert [h.symbol for h in _only_fresh(rows, 1)] == ["FRESH"]
    assert hit("ANCIENT", sessions=None).is_fresh_unknown is True


def test_negative_fresh_sessions_disables_the_filter():
    rows = [hit("A", sessions=500), hit("B", sessions=None)]
    assert _only_fresh(rows, -1) == rows


def test_full_list_applies_freshness_and_then_sorts_by_clear_by():
    rows = [hit("OLD", sessions=40, clear=0.1),
            hit("NEAR", sessions=1, clear=0.3),
            hit("FAR", sessions=1, clear=1.8)]
    params = SwingParams(fresh_sessions=1, max_clear_by_pct=2.0,
                         max_per_sector=0)
    out = _rank_and_trim({F_FULL: rows}, params)[F_FULL]
    assert [h.symbol for h in out] == ["NEAR", "FAR"]


def test_full_list_still_drops_names_far_past_the_barrier():
    rows = [hit("NEAR", sessions=1, clear=0.3),
            hit("SPENT", sessions=1, clear=9.6)]
    params = SwingParams(fresh_sessions=1, max_clear_by_pct=2.0,
                         max_per_sector=0)
    out = _rank_and_trim({F_FULL: rows}, params)[F_FULL]
    assert [h.symbol for h in out] == ["NEAR"]


def test_below_200_applies_freshness_too():
    rows = [hit("RECENT", sessions=1, to_slow=0.2),
            hit("STALE", sessions=99, to_slow=0.1)]
    params = SwingParams(fresh_sessions=1, max_to_slow_pct=3.0,
                         max_per_sector=0)
    out = _rank_and_trim({F_BELOW200: rows}, params)[F_BELOW200]
    assert [h.symbol for h in out] == ["RECENT"]


def test_squeeze_is_exempt_from_freshness():
    """A squeeze is a state, not a crossing. Applying recency would empty it."""
    rows = [Hit(symbol="COILED", side="long", bar=a_bar(), weekly=a_cpr(),
                smas=dict(SMAS), cluster_pct=1.2, sessions_since_cross=None)]
    params = SwingParams(fresh_sessions=1, max_per_sector=0)
    out = _rank_and_trim({F_SQUEEZE: rows}, params)[F_SQUEEZE]
    assert [h.symbol for h in out] == ["COILED"]


# --- pullback support quality ---------------------------------------------- #

def test_weekly_cpr_outranks_every_moving_average():
    assert hit("x", level_name="weekly TC").support_rank == 0
    assert hit("x", level_name="weekly pivot").support_rank == 0
    assert hit("x", level_name="SMA20").support_rank == 1
    assert hit("x", level_name="SMA50").support_rank == 2
    assert hit("x", level_name="SMA200").support_rank == 3


def test_pullback_prefers_the_cpr_even_when_the_ratio_is_lower():
    """"Prefer ones sitting on the weekly CPR rather than drooping to the 200."
    A droop to the 200 has given back everything the faster averages held."""
    rows = [hit("DROOPED", level_name="SMA200", ratio_parts=(9.0, 1.0)),
            hit("ON_CPR", level_name="weekly TC", ratio_parts=(3.0, 1.0))]
    params = SwingParams(min_pullback_ratio=2.0, max_per_sector=0)
    out = _rank_and_trim({F_PULLBACK: rows}, params)[F_PULLBACK]
    assert [h.symbol for h in out] == ["ON_CPR", "DROOPED"]


def test_pullback_ratio_still_orders_within_one_support():
    rows = [hit("WEAK", level_name="weekly TC", ratio_parts=(2.1, 1.38)),
            hit("STRONG", level_name="weekly TC", ratio_parts=(2.0, 0.60))]
    params = SwingParams(min_pullback_ratio=0.0, max_per_sector=0)
    out = _rank_and_trim({F_PULLBACK: rows}, params)[F_PULLBACK]
    assert [h.symbol for h in out] == ["STRONG", "WEAK"]


def test_pullback_is_exempt_from_freshness():
    """A pullback happens some time AFTER the crossing by definition, so
    filtering it on recency would empty the list."""
    rows = [hit("P", sessions=80, level_name="weekly TC", ratio_parts=(4.0, 1.0))]
    params = SwingParams(fresh_sessions=1, min_pullback_ratio=2.0,
                         max_per_sector=0)
    assert len(_rank_and_trim({F_PULLBACK: rows}, params)[F_PULLBACK]) == 1


def test_a_weak_pullback_is_still_cut_by_the_ratio():
    rows = [hit("GAVE_IT_BACK", level_name="weekly TC", ratio_parts=(2.0, 1.5))]
    params = SwingParams(min_pullback_ratio=2.0, max_per_sector=0)
    assert _rank_and_trim({F_PULLBACK: rows}, params)[F_PULLBACK] == []


# --- sector cap ------------------------------------------------------------ #

def test_sector_cap_keeps_the_best_two_not_the_first_two():
    rows = [hit("BANK_C", clear=1.5, sector="Financial Services"),
            hit("BANK_A", clear=0.1, sector="Financial Services"),
            hit("BANK_B", clear=0.2, sector="Financial Services"),
            hit("PHARMA", clear=1.9, sector="Healthcare")]
    params = SwingParams(fresh_sessions=-1, max_clear_by_pct=2.0,
                         max_per_sector=2)
    out = _rank_and_trim({F_FULL: rows}, params)[F_FULL]
    assert [h.symbol for h in out] == ["BANK_A", "BANK_B", "PHARMA"]


def test_defaults_are_the_measured_ones():
    p = SwingParams()
    assert p.fresh_sessions == 1          # today or yesterday
    assert p.sma_basis == "60m"           # the chart the reader is looking at
    assert p.min_turnover_inr == 1e8      # Rs 10 crore
    assert p.max_per_sector == 2


# --- dating the breakout --------------------------------------------------- #

def _hourly(spec):
    """[(session, [closes...])] -> hourly bars, 6 per session as NSE trades."""
    from datetime import datetime
    out = []
    for day, closes in spec:
        for n, c in enumerate(closes):
            out.append(Bar(ts=datetime(day.year, day.month, day.day,
                                       9 + n, 15, tzinfo=IST),
                           open=c, high=c, low=c, close=c, volume=100.0))
    return out


def _flat_weekly(level: float):
    """A weekly series whose CPR sits at `level`, completed and unchanging."""
    from datetime import datetime
    return [Bar(ts=datetime(2026, 11, d, 15, 30, tzinfo=IST),
                open=level, high=level, low=level, close=level, volume=1.0)
            for d in (2, 9, 16)]


def test_an_intraday_dip_does_not_reset_the_breakout_date():
    """The HDFCBANK case. It had been above its barrier for weeks, dipped
    below for three hourly bars on 2026-12-02, and recovered. Counting bars
    reported "3 bars ago" and put a month-old breakout top of the list."""
    from cprscan.swing import LONG, _cross_index, _sessions_between

    bars = _hourly([
        (date(2026, 11, 23), [95, 96, 97, 98, 99, 99]),     # below 100
        (date(2026, 11, 24), [101, 102, 103, 104, 105, 105]),  # BREAKOUT
        (date(2026, 11, 25), [106, 107, 106, 107, 108, 108]),
        (date(2026, 11, 26), [99, 99, 98, 101, 102, 103]),  # dips, recovers
    ])
    last_i = len(bars) - 1
    sma_at = lambda i: {20: 1.0}            # noqa: E731 - never the barrier
    weekly = _flat_weekly(100.0)

    cross = _cross_index(bars, sma_at, weekly, last_i, LONG)
    assert cross is not None
    assert bars[cross].session == date(2026, 11, 24)
    assert _sessions_between(bars, cross, last_i) == 2


def test_a_session_that_closes_below_does_reset_it():
    """The dip is only noise if the session RECOVERS by its close."""
    from cprscan.swing import LONG, _cross_index, _sessions_between

    bars = _hourly([
        (date(2026, 11, 24), [101, 102, 103, 104, 105, 105]),
        (date(2026, 11, 25), [104, 103, 102, 101, 99, 98]),   # closed BELOW
        (date(2026, 11, 26), [101, 102, 103, 104, 105, 106]),  # new breakout
    ])
    last_i = len(bars) - 1
    sma_at = lambda i: {20: 1.0}            # noqa: E731
    cross = _cross_index(bars, sma_at, weekly := _flat_weekly(100.0), last_i, LONG)
    assert weekly
    assert bars[cross].session == date(2026, 11, 26)
    assert _sessions_between(bars, cross, last_i) == 0


def test_a_breakout_today_is_zero_sessions_old():
    from cprscan.swing import LONG, _cross_index, _sessions_between

    bars = _hourly([
        (date(2026, 11, 25), [95, 96, 97, 98, 99, 99]),
        (date(2026, 11, 26), [99, 100, 101, 102, 103, 104]),
    ])
    last_i = len(bars) - 1
    cross = _cross_index(bars, lambda i: {20: 1.0}, _flat_weekly(100.0),
                         last_i, LONG)
    assert _sessions_between(bars, cross, last_i) == 0
