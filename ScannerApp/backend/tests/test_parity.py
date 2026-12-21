"""The app and the CLI must agree about which bar is current.

This is the one test that runs against the real cache and the real universe,
because it is the only way to check the thing it checks: that this app, reading
bars through `session.py`, lands on the same candle and computes the same levels
as `cpr.py swing`, which has been read against charts for months. A difference
here means the two disagree about what "now" is, which is the failure the whole
design exists to prevent.

### It is a containment check, not an equality check

The scanners are not the same scanners, and pretending otherwise would make the
test lie. The user's list asks for conditions CPR's filters do not have, and
vice versa:

    h_bull_full      above daily AND weekly AND monthly CPR + 20/50/200 SMA
    CLI `full`       above weekly CPR + 20/50/200 SMA
      -> the app is STRICTER, so app ⊆ CLI

    h_bull_below200  above 20/50 SMA, below 200        (no CPR condition)
    CLI `below_200`  above weekly CPR + 20/50, below 200
      -> the CLI is STRICTER, so CLI ⊆ app

Either containment breaking means the shared part — the bar, the SMAs, the CPRs
— diverged, which is exactly what is worth catching. Equality would only pass if
the scanners were duplicated, and duplicating them is what this app set out not
to do.

### As of a completed session, deliberately

Run intraday, the CLI reads the newest bar in the cache whether or not it is
from today, so at 14:00 it reports yesterday's last hourly bar as today's board
while this app reports `no_new_data`. Both are behaving as designed and
comparing them then measures nothing. Pinning to the newest *settled* session
means neither side needs to fetch and both read identical bars.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from app import config, runner
from app.session import HOURLY, session_end

pytestmark = pytest.mark.parity

# `_only_fresh` disables on a NEGATIVE value; 0 means "crossed today only".
# Passing 0 here would compare 30 names that broke out on the test date against
# every name currently beyond its levels, and the containment would fail for a
# reason that has nothing to do with bars.
#
# BOTH sides are now unfiltered. The app's directional scanners carry
# `fresh_sessions=0` of their own, so `runner.run` is handed the same OFF, and
# for the same reason: this suite exists to check that two codebases read the
# same bars, averages and CPRs, and a dating rule on one side only would
# convert a level disagreement into an arithmetic one. The dating itself is
# tested in `test_freshness.py`.
OFF = -1


@pytest.fixture(scope="module")
def world():
    try:
        cache = config.bar_cache()
        symbols = config.universe()
    except Exception as exc:                          # noqa: BLE001
        pytest.skip(f"shared bar cache unavailable: {exc}")
    if not symbols:
        pytest.skip("universe is empty")
    return cache, symbols


@pytest.fixture(scope="module")
def settled(world) -> date:
    """The newest session the settled cache holds, sampled."""
    cache, symbols = world
    newest = None
    for symbol in symbols[:20]:
        bars = cache.read(symbol, HOURLY)
        if bars and (newest is None or bars[-1].session > newest):
            newest = bars[-1].session
    if newest is None:
        pytest.skip("no hourly bars in the cache")
    return newest


@pytest.fixture(scope="module")
def app_hits(world, settled) -> dict[str, set[str]]:
    cache, symbols = world
    from app import boards
    out = runner.run(boards.get(HOURLY), cache, symbols,
                     session_end(settled) + timedelta(minutes=1),
                     fetch_live=False, fresh_sessions=OFF)
    assert out.status == "ok", out.note
    return {sid: {h.symbol for h in hits}
            for sid, hits in out.by_scanner().items()}


def _cli(cache, symbols, as_of, side: str = "long") -> dict[str, set[str]]:
    from cprscan.swing import SwingParams, scan_swing
    params = SwingParams(side=side, fresh_sessions=OFF, max_clear_by_pct=0,
                         max_to_slow_pct=0, max_to_monthly_pct=0,
                         max_per_sector=0, min_turnover_inr=0)
    result = scan_swing(symbols, cache, params, as_of)
    return {k: {h.symbol for h in v} for k, v in result.buckets.items()}


@pytest.fixture(scope="module")
def cli_long(world, settled) -> dict[str, set[str]]:
    return _cli(*world, settled)


@pytest.fixture(scope="module")
def cli_short(world, settled) -> dict[str, set[str]]:
    return _cli(*world, settled, side="short")


# --- the containments --------------------------------------------------------- #

def test_the_app_reads_the_same_session_as_the_cli(world, settled, app_hits):
    cache, symbols = world
    from cprscan.swing import SwingParams, scan_swing
    result = scan_swing(symbols[:20], cache,
                        SwingParams(side="long", fresh_sessions=OFF), settled)
    assert set(result.last_session.values()) == {settled}


def test_full_stack_is_a_subset_of_the_cli_full_filter(app_hits, cli_long):
    """The app adds daily and monthly CPR to the CLI's weekly-only condition,
    so every name it reports must also clear the CLI's looser test. A name here
    means the two disagree about the bar, the SMAs or the weekly CPR."""
    extra = app_hits["h_bull_full"] - cli_long.get("full", set())
    assert extra == set(), f"app-only names: {sorted(extra)}"


def test_the_cli_below200_is_a_subset_of_the_apps(app_hits, cli_long):
    """Containment runs the other way here: the CLI also requires the weekly
    CPR, which the user's list does not ask for."""
    extra = cli_long.get("below_200", set()) - app_hits["h_bull_below200"]
    assert extra == set(), f"CLI-only names: {sorted(extra)}"


def test_the_bearish_mirror_holds_too(app_hits, cli_short):
    extra = app_hits["h_bear_full"] - cli_short.get("full", set())
    assert extra == set(), f"app-only short names: {sorted(extra)}"


def test_the_extra_conditions_actually_remove_something(app_hits, cli_long):
    """Guards the containments against passing vacuously. If the app's daily
    and monthly CPR conditions excluded nobody, a subset assertion would hold
    even with the CPRs wired up wrongly."""
    assert app_hits["h_bull_full"], "no hits at all - the containment is vacuous"
    assert cli_long.get("full", set()) - app_hits["h_bull_full"], \
        "the daily/monthly CPR conditions rejected nothing"


def test_a_closed_scanner_and_its_about_to_close_twin_agree_after_the_close(
        app_hits):
    """After the session ends there is no forming bar, so the ABOUT_TO_CLOSE
    scanner has no answer and must report nothing rather than quietly falling
    back to the closed bar — which would make it a duplicate of its twin."""
    assert app_hits["h_bull_full_atc"] == set()


# --- the scanners added after the first slice -------------------------------- #

def test_the_cli_squeeze_is_a_subset_of_the_apps(app_hits, cli_long):
    """Same five levels and the same inside-the-band rule, both lifted from
    swing.py. CPR additionally requires a turnover floor and caps per sector,
    so its list can only be narrower."""
    extra = cli_long.get("squeeze", set()) - app_hits["h_squeeze"]
    assert extra == set(), f"CLI-only squeeze names: {sorted(extra)}"


def test_the_cli_undermonth_is_a_subset_of_the_apps(app_hits, cli_long):
    """Both read "short of the monthly" as 'has not cleared the TOP edge' —
    `not side.beyond(close, tc)`. Reading it as 'below the BOTTOM edge' instead
    emptied this list, which is how the bug was found.

    The app is stricter: it also requires the DAILY CPR, which swing.py has no
    concept of.
    """
    extra = app_hits["h_bull_undermonth"] - cli_long.get("under_monthly", set())
    assert extra == set(), \
        f"the app admitted names the looser CLI filter rejects: {sorted(extra)}"


def test_the_undermonth_list_is_not_empty(app_hits):
    """The guard against the bug recurring silently. Read as 'below the bottom
    edge' this list was empty, and an empty list looks exactly like a quiet
    market rather than a wrong condition."""
    assert app_hits["h_bull_undermonth"] or app_hits["h_bear_overmonth"], \
        "both sides empty - check the short_of semantics, not the market"


def test_the_bearish_band_mirrors_the_clis(app_hits, cli_short):
    extra = cli_short.get("below_200", set()) - app_hits["h_bear_above200"]
    assert extra == set(), f"CLI-only names: {sorted(extra)}"


def test_the_squeeze_is_not_mirrored_per_side(app_hits):
    """Direction-free, so each board carries exactly ONE squeeze list — no
    bullish and bearish copies to double-count the same names.

    One per timeframe, not one app-wide: the daily squeeze measures daily
    averages against the monthly CPR and is a genuinely different list.
    """
    from app.registry import SCANNERS
    from app.session import DAILY as D, HOURLY as H

    for timeframe in (H, D):
        per_board = [s.id for s in SCANNERS
                     if s.squeeze_cpr and s.timeframe == timeframe]
        assert len(per_board) == 1, (timeframe, per_board)
