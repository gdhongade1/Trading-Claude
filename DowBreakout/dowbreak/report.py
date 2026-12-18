"""Printing, and the standard a result has to clear before it is believed.

`summarise` is imported from `CPR/backtest/run.py`, not restated. The
statistics are the same statistics, and two versions of "what is expectancy in
R" is two versions to keep honest. Only the layout is local, because this
project's row labels (`dow_swing_low`, `neither CPR gate`) are longer than the
column CPR sized for `cpr_bc`.

What is added here is the verdict logic: the split-half test, the ablation
table and the comparison against a random-entry control. The split rule is
CPR's: matching signs are too weak a bar, because +0.5 R and +0.008 R are both
"positive" and the full-sample figure would still be one half carrying the
other. Both halves must be positive AND reach t >= 1.5 on their own.
"""

from __future__ import annotations

import statistics
from datetime import date

from . import bootstrap  # noqa: F401  - puts the sibling projects on sys.path

from backtest.run import summarise   # noqa: E402

MIN_T = 1.5


def print_table(rows: list[dict], title: str) -> None:
    print(f"\n  {title}")
    print(f"  {'stop':<18}{'target':<9}{'n':>6}{'win%':>7}{'exp R':>8}{'t':>7}"
          f"{'PF':>6}{'risk%':>7}{'net%':>9}{'holdbars':>9}{'maxDD_R':>9}"
          f"{'amb%':>6}")
    print("  " + "-" * 108)
    for r in rows:
        print(f"  {r['stop']:<18}{r['target']:<9}{r['n']:>6}{r['win']:>7.1f}"
              f"{r['exp_r']:>+8.3f}{r['t']:>+7.2f}{r['pf']:>6.2f}"
              f"{r['risk']:>7.2f}{r['net_pct']:>+9.0f}{r['hold']:>9.0f}"
              f"{r['dd_r']:>9.1f}{r['amb']:>6.1f}")


def midpoint(datasets) -> date:
    days = [b.session for d in datasets for b in (d.hourly[0], d.hourly[-1])]
    lo, hi = min(days), max(days)
    return lo + (hi - lo) / 2


def split_verdict(first: dict | None, second: dict | None) -> list[str]:
    """The sentence that decides whether a grid winner survives."""
    if not first or not second:
        return ["  NOT TESTABLE: one half produced no trades."]
    strong = [h for h in (first, second) if h["exp_r"] > 0 and h["t"] >= MIN_T]
    if len(strong) == 2:
        return ["  HOLDS: both halves positive and significant on their own."]
    if (first["exp_r"] > 0) != (second["exp_r"] > 0):
        return ["  SIGN FLIPS between halves - the full-sample figure is one "
                "good half averaged with one bad one."]
    weak = min((first, second), key=lambda h: h["t"])
    return [f"  ONE HALF CARRIES IT: the {weak['stop']} half is "
            f"{weak['exp_r']:+.3f} R at t = {weak['t']:+.2f} - "
            f"indistinguishable from zero.",
            "  Same sign is not the same as a reliable edge."]


def print_ablation(rows: list[dict], base: dict | None) -> None:
    """Each condition removed alone, against the full setup."""
    print("\n  ABLATION: each condition removed on its own")
    print(f"  {'variant':<24}{'n':>7}{'win%':>7}{'exp R':>8}{'t':>7}{'PF':>6}"
          f"{'vs full':>10}")
    print("  " + "-" * 69)
    for r in rows:
        delta = (f"{r['exp_r'] - base['exp_r']:+.3f} R"
                 if base and r is not base else "  --")
        print(f"  {r['stop']:<24}{r['n']:>7}{r['win']:>7.1f}"
              f"{r['exp_r']:>+8.3f}{r['t']:>+7.2f}{r['pf']:>6.2f}{delta:>10}")
    print("\n  A condition that changes neither the trade count nor the "
          "expectancy is not filtering anything.")


def print_control(real_trades: list, draws: list[list]) -> None:
    """The setup against random entries on the same screen.

    Beating every draw is necessary and not sufficient. Five draws is a small
    comparison and the draws themselves are noisy, so the number that decides
    this is the two-sample t on the DIFFERENCE: the setup's trades against all
    the random trades pooled. Reporting only the gap in means invites reading
    +0.07 R as an edge when the standard error on it is 0.05.
    """
    if not draws or not real_trades:
        print("\n  CONTROL: not enough trades to compare.")
        return
    real = [t.net_r for t in real_trades]
    per_draw = [statistics.mean([t.net_r for t in d]) for d in draws if d]
    pooled = [t.net_r for d in draws for t in d]
    if not pooled or not per_draw:
        print("\n  CONTROL: no random draw produced trades.")
        return

    mean_r, mean_c = statistics.mean(real), statistics.mean(pooled)
    print(f"\n  CONTROL: {len(draws)} random-entry draws on the same armed "
          f"sessions, same exits")
    print(f"  {'':<24}{'n':>7}{'exp R':>9}{'per-draw range':>22}")
    print("  " + "-" * 62)
    print(f"  {'the setup':<24}{len(real):>7}{mean_r:>+9.3f}")
    print(f"  {'random entry (pooled)':<24}{len(pooled):>7}{mean_c:>+9.3f}"
          f"{f'{min(per_draw):+.3f} .. {max(per_draw):+.3f}':>22}")

    edge = mean_r - mean_c
    se = (_var(real) / len(real) + _var(pooled) / len(pooled)) ** 0.5
    t = edge / se if se else 0.0
    beaten = sum(1 for m in per_draw if mean_r > m)
    share = 100.0 * mean_c / mean_r if mean_r > 0 else float("nan")

    print(f"\n  The trigger is worth {edge:+.3f} R per trade over entering at "
          f"random on the same setups,")
    print(f"  t = {t:+.2f} on the difference ({beaten} of {len(per_draw)} "
          f"draws beaten).")
    if mean_r > 0 and mean_c > 0:
        print(f"  {share:.0f}% of the setup's {mean_r:+.3f} R is what the "
              f"screen and the market paid without it.")
    if abs(t) < 2.0:
        print("  NOT SIGNIFICANT: the trigger is indistinguishable from a "
              "random entry on the same screen.")


def _var(xs: list[float]) -> float:
    return statistics.variance(xs) if len(xs) > 1 else 0.0


def print_excursion(rows: list, quantiles) -> None:
    """How far losers ran the right way before turning round."""
    from .excursion import STOP_EXITS

    losers = [e for e in rows if e.reason in STOP_EXITS]
    winners = [e for e in rows if e.reason not in STOP_EXITS]
    if not losers:
        print("\n  no trades exited at the stop.")
        return

    print(f"\n  MAXIMUM FAVOURABLE EXCURSION of the {len(losers)} trades that "
          f"ended at the stop")
    print("  how far each ran in your favour before it turned round\n")
    print(f"  {'percentile':<14}{'MFE %':>10}{'net of costs %':>17}"
          f"{'MFE in R':>11}")
    print("  " + "-" * 52)
    raw = quantiles([e.mfe_pct for e in losers])
    net = quantiles([e.mfe_net_pct for e in losers])
    in_r = quantiles([e.mfe_r for e in losers])
    labels = {0: "minimum", 50: "median", 100: "maximum"}
    for p in sorted(raw):
        print(f"  {labels.get(p, f'{p}th'):<14}{raw[p]:>10.2f}"
              f"{net[p]:>17.2f}{in_r[p]:>11.2f}")

    flat = sum(1 for e in losers if e.never_green)
    print(f"\n  {flat} of {len(losers)} ({100.0 * flat / len(losers):.0f}%) "
          f"never showed a net profit at any point.")
    if winners:
        wr = quantiles([e.mfe_r for e in winners], (50,))
        print(f"  For comparison, the median winner reached {wr[50]:.2f} R "
              f"at its best.")


def print_breakeven(rows: list[dict], base_exp_r: float) -> None:
    """What a breakeven stop would have cost or earned."""
    print("\n  BREAKEVEN STOP: move the stop to the entry price once the "
          "trade has run N R")
    print(f"  {'arm at':<10}{'rescued':>10}{'truncated':>12}{'unchanged':>12}"
          f"{'exp R':>9}{'vs now':>10}")
    print("  " + "-" * 63)
    for r in rows:
        print(f"  {r['arm_at_r']:<10.1f}{r['rescued']:>10}"
              f"{r['truncated']:>12}{r['unchanged']:>12}"
              f"{r['exp_r']:>+9.3f}{r['exp_r'] - base_exp_r:>+10.3f}")
    print("\n  'truncated' are winners the rule closed at breakeven that "
          "would have run on.")
    print("  Breakeven is a small net LOSS after the round-trip toll, not a "
          "scratch.")
