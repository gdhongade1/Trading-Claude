"""Dating a breakout: did it begin in the session being scanned?

The defect this closes: `h_bull_full` asks "is price above the stack", which is
a STATE, and the board exists to report the EVENT. A name that cleared
everything on Monday was still at the top of Wednesday's list.

The two rules worth testing, both lifted from `CPR/cprscan/swing.py` rather
than invented here:

1. **Dated on session closes, not on bars.** `_cross_index`'s docstring records
   the bug: HDFCBANK had been above its barrier since early November, dipped
   below the weekly TC for three hourly bars on 2026-12-02 and recovered at
   12:15; a bar-counting rule called that "crossed 3 bars ago" and sorted a
   month-old breakout to the top of a list whose purpose is finding new ones.
   `test_an_intraday_wobble_does_not_make_an_old_breakout_new_again` is that
   bug, in miniature.
2. **Each bar judged against its own levels.** `_beyond_at`: the weekly CPR
   steps weekly and the averages move every bar, so reusing today's levels
   misdates every crossing.

Elsewhere: `test_registry.py` reads every scanner with the gate OFF, because
its subject is which level binds; it owns the assertion that the gate is
switched ON across the right half of the registry. The live numbers this
produced are in `ScannerApp/README.md`.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from conftest import FRIDAY, at, bar

from app.levels import SymbolView
from app.registry import SCANNERS, BY_ID, evaluate, wants_freshness
from app.session import DAILY, HOURLY, MONTHLY, WEEKLY, BarChoice

from cprscan.indicator import cpr_from

# One session before FRIDAY. The fixtures below never cross a weekend, so the
# arithmetic is not the subject.
THURSDAY = FRIDAY.replace(day=FRIDAY.day - 1)


def _cpr(high: float, low: float, close: float):
    return cpr_from(bar(FRIDAY, 9, 15, close=close, high=high, low=low))


# Levels a 100 close clears outright, and the same shape shifted up so that a
# 100 close clears nothing.
UNDER = _cpr(88.0, 84.0, 85.0)          # TC 86
OVER = _cpr(140.0, 120.0, 138.0)        # BC above 100
LOW_SMAS = {20: 90.0, 50: 85.0, 200: 80.0}
HIGH_SMAS = {20: 110.0, 50: 115.0, 200: 120.0}


def _at(session, close: float, *, cpr=UNDER, smas=None, prior=None,
        hour: int = 15, minute: int = 15) -> SymbolView:
    """One view, with its own levels. `prior` is attached, never nested."""
    return SymbolView(
        symbol="TEST", bar=bar(session, hour, minute, close=close),
        choice=BarChoice(bar_ts=at(session, hour, minute), complete=True),
        cprs={i: cpr for i in (DAILY, WEEKLY, MONTHLY)},
        smas=LOW_SMAS if smas is None else smas,
        prior_session=prior)


FULL = BY_ID["h_bull_full"]
assert FULL.fresh_sessions == 0, "the fixture scanner must be a dated one"


# --- the request ------------------------------------------------------------ #

def test_a_breakout_that_began_this_session_fires():
    """Yesterday the close was inside the stack; today it is above all of it."""
    yesterday = _at(THURSDAY, 85.0)
    assert evaluate(FULL, _at(FRIDAY, 100.0, prior=yesterday)) is not None


def test_a_breakout_that_was_already_in_place_yesterday_is_refused():
    """The whole request. Measured on the real cache: the daily full-stack list
    goes from 76 names to 55, and HDFCBANK is one of the twenty-one dropped -
    it closed 879.00 on 16 Dec, above its own daily TC of 877.51 and every
    other level, so it had been there a session already."""
    yesterday = _at(THURSDAY, 100.0)
    assert evaluate(FULL, _at(FRIDAY, 100.0, prior=yesterday)) is None


def test_the_names_are_dated_rather_than_lost():
    """A name refused today was admitted on the session it actually crossed.
    Checked across the whole F&O universe over twelve daily sessions: every one
    of the 76 names standing above the stack on 17 Dec was reported fresh on
    some session in the window - nothing is permanently invisible."""
    crossed = _at(FRIDAY, 100.0, prior=_at(THURSDAY, 85.0))
    sat = _at(FRIDAY + (FRIDAY - THURSDAY), 100.0, prior=_at(FRIDAY, 100.0))
    assert evaluate(FULL, crossed) is not None
    assert evaluate(FULL, sat) is None


# --- rule 1: sessions, not bars ---------------------------------------------- #

def test_an_intraday_wobble_does_not_make_an_old_breakout_new_again():
    """**The bug this is written to prevent.** `prev_close` is the previous
    BAR's close, and a name oscillating around its levels dips below on some
    bar most days. If freshness read that, the names that looked newest would
    be the ones that had sat there longest - which is precisely what happened
    to HDFCBANK on 2026-12-02 in `swing.py`.

    So: previous bar below the stack, previous SESSION's close above it. The
    session wins and the name is refused.
    """
    view = _at(FRIDAY, 100.0, prior=_at(THURSDAY, 100.0))
    assert evaluate(FULL, replace(view, prev_close=85.0)) is None


def test_prev_close_is_not_consulted_by_the_dating_rule_at_all():
    """The mirror of the wobble: a previous bar ABOVE the stack must not make a
    genuine crossing stale either. `prev_close` remains what it was - the
    previous bar against TODAY's level, which is right for a fixed pivot like a
    swing high and wrong for an average that moves every bar."""
    view = _at(FRIDAY, 100.0, prior=_at(THURSDAY, 85.0))
    assert evaluate(FULL, replace(view, prev_close=100.0)) is not None


# --- rule 2: each bar against its own levels ---------------------------------- #

def test_the_prior_session_is_judged_by_its_own_levels_not_todays():
    """The close is identical on both sessions; only the levels differ. If the
    gate reused today's levels it would get this backwards.

    Yesterday price was below its own averages, so the breakout is new, even
    though that same close clears TODAY's averages comfortably.
    """
    yesterday = _at(THURSDAY, 100.0, smas=HIGH_SMAS, cpr=OVER)
    assert evaluate(FULL, _at(FRIDAY, 100.0, prior=yesterday)) is not None


def test_and_the_converse_a_rising_average_does_not_manufacture_freshness():
    """Yesterday's close cleared yesterday's lower averages. Today's close is
    the same number and today's averages are also cleared - nothing crossed, the
    averages simply moved. Refused."""
    yesterday = _at(THURSDAY, 100.0, smas={20: 70.0, 50: 65.0, 200: 60.0})
    assert evaluate(FULL, _at(FRIDAY, 100.0, prior=yesterday)) is None


# --- refusals ----------------------------------------------------------------- #

def test_no_prior_session_is_a_refusal_rather_than_an_admission():
    """"Cannot tell" is not "must be new". The first testable bar of a series
    has nothing behind it, and admitting it would put every freshly listed name
    on every board at once."""
    assert evaluate(FULL, _at(FRIDAY, 100.0, prior=None)) is None


def test_a_prior_session_missing_an_average_is_a_refusal():
    """Same rule as everywhere else in this codebase: a missing level is a
    refusal, never a pass. Found in practice - the forex fixture in
    `test_forex.py` had 260 five-minute bars, enough for the final bar's 200
    SMA but not for the previous session's."""
    thin = _at(THURSDAY, 85.0, smas={20: 90.0, 50: 85.0})
    assert evaluate(FULL, _at(FRIDAY, 100.0, prior=thin)) is None


def test_a_negative_setting_disables_the_check_entirely():
    """CPR's convention, kept deliberately: 0 is a real setting meaning "began
    in this session", so it cannot double as the off switch. The parity suite
    and `test_registry.py` both rely on this."""
    off = replace(FULL, fresh_sessions=-1)
    assert evaluate(off, _at(FRIDAY, 100.0, prior=_at(THURSDAY, 100.0))) is not None
    assert evaluate(off, _at(FRIDAY, 100.0, prior=None)) is not None


def test_the_gate_runs_after_the_conditions_not_instead_of_them():
    """A name that fails the stack is refused for failing the stack, whatever
    its prior session says. Order matters for cost as much as for correctness:
    the gate re-evaluates every condition at an earlier bar."""
    assert evaluate(FULL, _at(FRIDAY, 50.0, prior=_at(THURSDAY, 20.0))) is None


# --- which scanners are dated ---------------------------------------------- #

def test_the_bearish_side_is_dated_the_same_way():
    """Not a symmetry assumption - `_conditions_hold` is direction-free, and
    this pins that the bear scanners inherit it rather than needing their own
    branch."""
    bear = BY_ID["h_bear_full"]
    fell = _at(FRIDAY, 100.0, cpr=OVER, smas=HIGH_SMAS,
               prior=_at(THURSDAY, 112.0, cpr=OVER, smas=HIGH_SMAS))
    sat = _at(FRIDAY, 100.0, cpr=OVER, smas=HIGH_SMAS,
              prior=_at(THURSDAY, 100.0, cpr=OVER, smas=HIGH_SMAS))
    assert evaluate(bear, fell) is not None
    assert evaluate(bear, sat) is None


@pytest.mark.parametrize("sid", ["h_squeeze", "d_squeeze", "w_squeeze",
                                 "h_narrow_weekly_cpr", "d_narrow_monthly_cpr"])
def test_the_narrow_cpr_and_squeeze_scanners_are_not_dated(sid):
    """A narrow CPR is a state, not a crossing, and so is a squeeze.
    `swing.py:604` reaches the same conclusion about the same question. "The CPR
    narrowed today" would be a different and much rarer list than the one that
    was asked for."""
    assert BY_ID[sid].fresh_sessions < 0


@pytest.mark.parametrize("sid", ["h_bull_dowbreak", "h_bear_dowbreak",
                                 "d_bull_dowbreak", "d_bear_dowbreak",
                                 "h_bull_swingbreak", "d_bull_swingbreak",
                                 "w_bull_swingbreak",
                                 "h_bull_llcrc", "d_bull_llcrc",
                                 "w_bull_llcrc"])
def test_the_scanners_that_already_date_themselves_are_left_alone(sid):
    """Dow, swing-break and LL CRC each require their own break to be new, on a
    BAR basis, which is stricter than a session. Layering a session gate on top
    would mean two rules had to be read together to know what a panel contains
    - and the measurement bears this out: on the real daily board these panels
    were byte-identical with the gate on and off."""
    assert BY_ID[sid].fresh_sessions < 0


def test_every_scanner_is_either_dated_or_deliberately_not():
    """Asserted over the registry rather than per id, so a scanner added later
    cannot quietly miss the rule - it will land on one side of this partition
    by construction and the count below will move."""
    dated = [s.id for s in SCANNERS if s.fresh_sessions >= 0]
    spared = [s for s in SCANNERS if s.fresh_sessions < 0]
    assert len(dated) + len(spared) == len(SCANNERS)
    # Every spared scanner has a reason, and the reason is a flag on itself.
    for s in spared:
        assert s.is_structural or s.is_dow or s.swing_breakout or s.llcrc, s.id
    # And every dated one is a plain price-vs-level scanner.
    for s in SCANNERS:
        if s.fresh_sessions >= 0:
            assert not (s.is_structural or s.is_dow or s.swing_breakout
                        or s.llcrc), s.id
    # 18 closed-mode + the 2 hourly forming-bar previews, which are dated on
    # the same terms as the twins they preview: a preview of a name that has
    # been above the stack all day is not a heads-up.
    assert len(dated) == 20, "20 directional CPR/SMA scanners across four boards"


@pytest.mark.parametrize("timeframe", [HOURLY, DAILY, WEEKLY, "forex"])
def test_every_board_asks_for_the_prior_session(timeframe):
    """What gates the cost in `runner.run`. Every board carries at least one
    dated scanner, so in practice the view is always built - but the gate stays,
    because a board of narrow CPR and reclaim panels only should not pay for
    it."""
    assert wants_freshness(timeframe) is True


def test_a_board_of_undated_scanners_alone_would_not_pay_for_it():
    """The gate is real rather than vestigial."""
    from app import registry
    structural = tuple(s for s in SCANNERS if s.is_structural)
    with pytest.MonkeyPatch.context() as m:
        m.setattr(registry, "for_timeframe", lambda tf: structural)
        assert registry.wants_freshness(HOURLY) is False
