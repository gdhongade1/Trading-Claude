# backtest

Tests the weekly-CPR swing entry and searches for the best exit levels.

Reads `cprscan` (the scanner package) for the CPR maths and the bar cache, and
**never modifies it**.

## Commands

```bash
cd /Users/dhongadg/Ganesh/P_Data/Trading/Trading-Claude/CPR

python3 backtest/run.py --grid                       # every stop x target pair
python3 backtest/run.py --grid --sma-basis 1d        # daily SMAs instead of 1h
python3 backtest/run.py --stop cpr_s2 --target rr3.0 --split
python3 backtest/run.py --grid --limit-symbols 30    # quick look
```

## The strategy

**Entry** — a 1h candle CLOSES above the weekly CPR (above TC) and above the
20/50/200 SMA. Only the bar that first crosses up counts: once a stock trends
above its CPR, every later 1h bar also qualifies, so without a crossing rule
the backtest would "enter" hundreds of times in one move and the statistics
would describe the trend rather than the signal.

**Exits** — searched, not assumed. Stops: `cpr_bc`, `cpr_pivot`, `cpr_s1`,
`cpr_s2`, `sma20`, `sma50`, `sma200`. Targets: `cpr_r1`, `cpr_r2`, `cpr_r3`,
plus `rr1.0`/`rr2.0`/`rr3.0` as controls. Levels are taken from the CPR
governing the entry week and held static for the trade.

`--sma-basis` matters: 200 bars of 1h is ~28 sessions, 200 daily bars is nearly
a year. Different strategies wearing the same three numbers, so both are tested.

## What the search found

**Nifty F&O, 210 symbols, 1h bars, Dec 2023 – Nov 2026, delivery costs.**

Best pairs with daily SMAs (1,430 entry crossings):

| stop | target | n | win% | exp R | t | PF | median risk | hold |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| cpr_s2 | rr3.0 | 1429 | 37.2 | +0.318 | +6.53 | 1.61 | 7.74% | 211 bars |
| sma200 | rr3.0 | 968 | 42.7 | +0.287 | +4.47 | **2.78** | 6.98% | 202 |
| sma50 | rr3.0 | 1731 | 36.0 | +0.214 | +4.47 | 1.70 | 5.64% | 91 |
| cpr_s2 | rr2.0 | 1818 | 43.1 | +0.199 | +5.85 | 1.45 | 7.82% | 158 |

Worst, for contrast: `sma20 / cpr_r1` at **−0.444 R**, `cpr_pivot / rr1.0` at
−0.390.

Three findings, and the second was not what the question expected:

**1. The stop is what matters, and it must be WIDE.** `cpr_s2` (the second
weekly support, ~7.8% away) and `sma200` work. Tight stops are catastrophic:
`cpr_pivot`, `sma20` and `sma50` on 1h bars all land between −0.32 and −0.44 R.
A weekly-CPR entry needs room to breathe for six weeks.

**2. CPR levels are the wrong TARGET.** No CPR resistance beat a plain
R-multiple. With the same `cpr_s2` stop, `cpr_r3` returns +0.029 R against
`rr3.0`'s +0.318. R1 is far too near a stop this wide — reward:risk is already
lost before the trade starts. So: **CPR level for the stop, R-multiple for the
target.**

**3. It does not survive out of sample.** Splitting the 3 years at 2025-05-29:

| half | n | win% | exp R | t |
|---|---:|---:|---:|---:|
| first | 872 | 39.8 | **+0.514** | +7.80 |
| second | 559 | 32.9 | **+0.008** | +0.12 |

The second half is indistinguishable from zero. The full-sample +0.318 R is one
strong half averaged with one flat one — and it was the best of 42 pairs tried.
Same sign in both halves is not the same as a reliable edge, and `run.py` says
so rather than reporting "consistent".

## Honest limits

- **3 years of 1h data** is the cache ceiling, so "out of sample" is 18 months
  per half. A flat second half could be regime rather than decay; it cannot be
  told apart with this much data.
- **42 rule pairs** were searched. Expect the best cell to be optimistic by
  construction; the split is there precisely to deflate it.
- Levels are **static** for the trade's life. A rolling weekly CPR is a
  different strategy and would need its own row.
- No portfolio cap: every setup is taken, so this measures the signal and not
  a capital-allocation decision. Median hold is ~200 bars (6 weeks), so a real
  book would hold many of these at once.

## Tests

```bash
python3 -m pytest backtest/tests/ -q
```

Ten tests on the week alignment. The one that matters,
`test_consecutive_weekly_bars_each_govern_the_following_week`, exists because
the first version used an exclusive bound and wrote NO levels for consecutive
weekly bars — every symbol reported zero setups, which is indistinguishable
from "the strategy never triggers".
