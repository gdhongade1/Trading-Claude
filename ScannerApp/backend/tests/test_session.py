"""Bar completeness against a frozen clock.

Every one of these is a question `cprscan.indicator.period_is_over` answers
wrongly for this app's purpose, because it is date-aware and these are about
the clock.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from conftest import FRIDAY, MONDAY, at, bar

from app.session import (
    DAILY,
    HOURLY,
    BarChoice,
    MONTHLY,
    WEEKLY,
    bar_end,
    bar_is_complete,
    choose,
    forming_bar,
    period_progress,
    is_trading_day,
    last_complete_bar,
    split,
)


# --- the measurement that prompted this module ----------------------------- #

def test_the_bar_observed_forming_live_is_called_forming():
    """At 12:45 on 18 Dec the 60m bar stamped 12:15 carried a third of the
    volume of the completed 11:15 bar. It must not be called complete."""
    b = bar(FRIDAY, 12, 15)
    assert not bar_is_complete(b.ts, HOURLY, at(FRIDAY, 12, 45))
    assert bar_is_complete(b.ts, HOURLY, at(FRIDAY, 13, 16))


@pytest.mark.parametrize("hh,mm,done", [
    (13, 14, False),   # one minute short
    (13, 15, True),    # exactly its end
    (13, 16, True),
])
def test_an_hourly_bar_completes_exactly_at_its_end(hh, mm, done):
    assert bar_is_complete(bar(FRIDAY, 12, 15).ts, HOURLY,
                           at(FRIDAY, hh, mm)) is done


def test_the_last_bar_of_a_session_is_short_and_still_completes():
    """Stamped 15:15 but covering only 15:15-15:30, because NSE shuts. Without
    clipping to the close it would stay 'forming' until 16:15, which is after
    the market has gone home."""
    b = bar(FRIDAY, 15, 15)
    assert bar_end(b.ts, HOURLY) == at(FRIDAY, 15, 30)
    assert not bar_is_complete(b.ts, HOURLY, at(FRIDAY, 15, 29))
    assert bar_is_complete(b.ts, HOURLY, at(FRIDAY, 15, 30))


# --- daily, where period_is_over returns True unconditionally --------------- #

def test_todays_daily_bar_is_not_complete_during_the_session():
    """The whole reason this module exists. `period_is_over(today, DAILY)` is
    True at any hour; here, at 15:00, today is plainly not finished."""
    b = bar(FRIDAY, 9, 15)
    assert not bar_is_complete(b.ts, DAILY, at(FRIDAY, 15, 0))
    assert bar_is_complete(b.ts, DAILY, at(FRIDAY, 15, 30))


def test_the_daily_scan_time_of_3pm_sees_today_as_forming():
    assert not bar_is_complete(bar(FRIDAY, 9, 15).ts, DAILY, at(FRIDAY, 15, 0))


# --- weekly and monthly ----------------------------------------------------- #

def test_a_weekly_bar_runs_to_the_friday_of_its_week():
    b = bar(MONDAY, 9, 15)               # Monday 14 Dec
    assert bar_end(b.ts, WEEKLY) == at(FRIDAY, 15, 30)
    assert not bar_is_complete(b.ts, WEEKLY, at(FRIDAY, 12, 0))
    assert bar_is_complete(b.ts, WEEKLY, at(FRIDAY, 15, 30))


def test_the_weekly_scan_time_of_friday_noon_sees_this_week_as_forming():
    """3.5 hours before the weekly candle closes."""
    assert not bar_is_complete(bar(MONDAY, 9, 15).ts, WEEKLY,
                               at(FRIDAY, 12, 0))


def test_a_monthly_bar_ends_on_the_last_weekday_of_its_month():
    b = bar(date(2026, 12, 1), 9, 15)
    end = bar_end(b.ts, MONTHLY)
    assert end.date() == date(2026, 12, 31)      # a Thursday
    assert end.weekday() < 5


def test_a_month_ending_at_a_weekend_backs_up_to_the_friday():
    b = bar(date(2026, 1, 1), 9, 15)             # Jan 2026 ends Sat 31st
    assert bar_end(b.ts, MONTHLY).date() == date(2026, 1, 30)


def test_an_unknown_interval_is_refused_not_guessed():
    with pytest.raises(ValueError, match="does not handle"):
        bar_end(bar(FRIDAY, 9, 15).ts, "3mo")


# --- splitting a real session ----------------------------------------------- #

def test_split_puts_the_forming_bar_on_its_own(hourly_session):
    done, forming = split(hourly_session, HOURLY, at(FRIDAY, 12, 45))
    assert [b.ts.hour for b in done] == [9, 10, 11]
    assert forming is not None and forming.ts.hour == 12


def test_before_the_open_nothing_is_complete(hourly_session):
    done, forming = split(hourly_session, HOURLY, at(FRIDAY, 9, 20))
    assert done == []
    assert forming is not None and forming.ts.hour == 9


def test_after_the_close_everything_is_complete(hourly_session):
    done, forming = split(hourly_session, HOURLY, at(FRIDAY, 15, 35))
    assert len(done) == len(hourly_session)
    assert forming is None


def test_last_complete_bar_is_the_previous_hour_not_the_current(hourly_session):
    """At 12:45 the answer is the 11:15 bar, which closed at 12:15 - NOT the
    12:15 bar, which is the trap."""
    b = last_complete_bar(hourly_session, HOURLY, at(FRIDAY, 12, 45))
    assert b.ts.hour == 11


def test_empty_input_yields_nothing_rather_than_raising():
    assert split([], HOURLY, at(FRIDAY, 12, 45)) == ([], None)
    assert last_complete_bar([], HOURLY, at(FRIDAY, 12, 45)) is None
    assert forming_bar([], HOURLY, at(FRIDAY, 12, 45)) is None


def test_a_stray_future_stamp_does_not_become_a_second_forming_bar():
    """A provider glitch should not silently widen what 'forming' means."""
    bars = [bar(FRIDAY, 9, 15), bar(FRIDAY, 12, 15), bar(FRIDAY, 14, 15)]
    done, forming = split(bars, HOURLY, at(FRIDAY, 12, 45))
    assert forming.ts.hour == 12, "the first incomplete bar, not the latest"
    assert [b.ts.hour for b in done] == [9]


# --- choose(): the mode a scanner asks for ---------------------------------- #

def test_choose_closed_returns_the_completed_bar(hourly_session):
    b, pick = choose(hourly_session, HOURLY, at(FRIDAY, 12, 45), forming=False)
    assert b.ts.hour == 11
    assert pick.complete
    assert "closed" in pick.label


def test_choose_forming_returns_the_forming_bar(hourly_session):
    b, pick = choose(hourly_session, HOURLY, at(FRIDAY, 12, 45), forming=True)
    assert b.ts.hour == 12
    assert not pick.complete
    assert "forming" in pick.label


def test_choose_never_substitutes_one_mode_for_the_other(hourly_session):
    """After the close nothing is forming. An 'about to close' scanner must get
    None, not the completed bar dressed up as one - that would turn an
    about-to-close list into a closed list without saying so."""
    b, pick = choose(hourly_session, HOURLY, at(FRIDAY, 16, 0), forming=True)
    assert b is None
    assert pick.bar_ts is None
    assert pick.label == "no bar"


def test_choose_before_the_open_has_no_completed_bar(hourly_session):
    b, _ = choose(hourly_session, HOURLY, at(FRIDAY, 9, 20), forming=False)
    assert b is None


# --- the maturity gate on a forming bar -------------------------------------- #
#
# The hourly board is scanned TWICE per candle: at :10, five minutes before the
# close, for the preview; and at :18, just after it, so the closed-mode
# scanners judge the bar that has actually closed rather than one 55 minutes
# old. At that second tick the NEXT candle is three minutes old, and a preview
# of it would be a preview of noise. `min_progress` is what refuses it.

def test_progress_is_the_fraction_of_the_period_elapsed(hourly_session):
    ts = hourly_session[2].ts                      # the 11:15 bar
    assert period_progress(ts, HOURLY, at(FRIDAY, 11, 15)) == 0.0
    assert period_progress(ts, HOURLY, at(FRIDAY, 11, 45)) == pytest.approx(0.5)
    assert period_progress(ts, HOURLY, at(FRIDAY, 12, 10)) == pytest.approx(
        55 / 60, abs=1e-6)


def test_progress_is_clamped_at_both_ends(hourly_session):
    """A bar read long after its close reports 1.0, not more; a stray future
    stamp reports 0.0, not a negative. Either would make a threshold
    comparison mean the opposite of what it says."""
    ts = hourly_session[2].ts
    assert period_progress(ts, HOURLY, at(FRIDAY, 15, 0)) == 1.0
    assert period_progress(ts, HOURLY, at(FRIDAY, 9, 30)) == 0.0


def test_the_ten_past_tick_gets_its_preview(hourly_session):
    """Five minutes before the close, 55/60 of the candle exists. This is the
    whole point of firing early, so it must not be gated out."""
    b, pick = choose(hourly_session, HOURLY, at(FRIDAY, 12, 10), forming=True,
                     min_progress=0.75)
    assert b is not None
    # Stamped with the period's START, so the candle closing at 12:15 is the
    # 11:15 one. This is the bar the 12:10 tick is previewing.
    assert b.ts.hour == 11
    assert not pick.complete


def test_the_eighteen_past_tick_gets_no_preview(hourly_session):
    """Three minutes into the next candle. The bar EXISTS - this is not the
    'nothing is forming' case - and it is refused anyway, because 5% of a
    candle cannot support a claim about where it will close."""
    b, pick = choose(hourly_session, HOURLY, at(FRIDAY, 12, 18), forming=True,
                     min_progress=0.75)
    assert b is None
    assert pick.bar_ts is None
    # Without the gate the same call returns that three-minute-old bar, which
    # is exactly what would have been published.
    ungated, _ = choose(hourly_session, HOURLY, at(FRIDAY, 12, 18),
                        forming=True)
    assert ungated is not None and ungated.ts.hour == 12


def test_the_gate_is_off_by_default_and_never_touches_closed_mode(
        hourly_session):
    """Every closed-mode caller passes nothing, so the default must be inert.
    A gate that leaked into CLOSED would empty every panel on the board."""
    assert choose(hourly_session, HOURLY, at(FRIDAY, 12, 18),
                  forming=True)[0] is not None
    for progress in (0.0, 0.75, 1.0):
        b, _ = choose(hourly_session, HOURLY, at(FRIDAY, 12, 18),
                      forming=False, min_progress=progress)
        assert b is not None and b.ts.hour == 11


# --- trading days ----------------------------------------------------------- #

@pytest.mark.parametrize("offset,trading", [
    (0, True),    # Friday
    (1, False),   # Saturday
    (2, False),   # Sunday
    (3, True),    # Monday
])
def test_weekends_are_not_trading_days(offset, trading):
    assert is_trading_day(FRIDAY + timedelta(days=offset)) is trading


# --- one definition, not two ------------------------------------------------ #

def test_the_completeness_arithmetic_is_llreclaims_not_a_copy():
    """The cache writer must refuse to WRITE a forming bar and the scanners must
    refuse to READ one. Two copies of that rule would drift, and the drift would
    be invisible — both sides would keep returning confident answers.

    So `llreclaim.bars` owns it and this module wraps it. If someone
    reintroduces a local copy, this fails.
    """
    from llreclaim import bars as canonical
    from app import session

    assert session.IST is canonical.IST
    assert session._SPAN is canonical.INTRADAY_SPAN
    assert session.session_end is canonical.session_end
    assert session.OPEN is canonical.SESSION_OPEN
    assert session.CLOSE is canonical.SESSION_CLOSE


def test_both_layers_agree_on_every_interval_they_both_model():
    """The wrapper may differ on the FAILURE policy but never on the answer."""
    from llreclaim.bars import bar_end as canonical_bar_end
    from app.session import bar_end

    ts = at(FRIDAY, 12, 15)
    for interval in (HOURLY, DAILY, WEEKLY, MONTHLY):
        assert bar_end(ts, interval) == canonical_bar_end(ts, interval), interval


# --- the bar label, per interval -------------------------------------------- #

def test_an_intraday_label_keeps_the_time_of_day():
    choice = BarChoice(bar_ts=at(FRIDAY, 13, 15), complete=True,
                       interval=HOURLY)
    assert choice.label == "2026-12-18 13:15 (closed)"


def test_a_daily_label_drops_the_midnight_stamp():
    """Daily bars are stamped 00:00, and "2026-12-18 00:00" invites a second of
    wondering what happened at midnight. The label's whole value is being
    readable at a glance and not misreadable."""
    choice = BarChoice(bar_ts=at(FRIDAY, 0, 0), complete=False,
                       interval=DAILY)
    assert choice.label == "2026-12-18 (forming)"


def test_a_weekly_label_says_which_week():
    choice = BarChoice(bar_ts=at(MONDAY, 0, 0), complete=False,
                       interval=WEEKLY)
    assert choice.label == "week of 2026-12-14 (forming)"


def test_a_monthly_label_is_the_month():
    choice = BarChoice(bar_ts=at(date(2026, 12, 1), 0, 0), complete=True,
                       interval=MONTHLY)
    assert choice.label == "Dec 2026 (closed)"


def test_no_bar_says_so():
    assert BarChoice(bar_ts=None, complete=False, interval=DAILY).label == \
        "no bar"


def test_every_label_states_whether_the_bar_closed():
    """The one thing the label must never omit."""
    for interval in (HOURLY, DAILY, WEEKLY, MONTHLY):
        for complete, word in ((True, "closed"), (False, "forming")):
            label = BarChoice(bar_ts=at(FRIDAY, 9, 15), complete=complete,
                              interval=interval).label
            assert word in label, (interval, complete)


def test_choose_stamps_the_interval_on_the_choice(hourly_session):
    """So the label can format itself without the caller remembering to."""
    _, choice = choose(hourly_session, HOURLY, at(FRIDAY, 13, 45),
                       forming=False)
    assert choice.interval == HOURLY
