# DowBreakout

Testing a **Dow-theory reversal breakout**, filtered by CPR, executed on the
hourly chart.

> 1. Daily downtrend — lower highs **and** lower lows.
> 2. Price breaks the lowest high. Above the monthly CPR and the weekly CPR,
>    and above the 20/50/200 SMA on **both** the hourly and the daily.
> 3. Enter on the hourly breakout candle.

```bash
cd /Users/dhongadg/Ganesh/P_Data/Trading/Trading-Claude/DowBreakout
```

**Verdict: it clears the bar, on a small sample.** +0.356 R per trade over 136
trades, t = +2.30, it survives a split-half and it beats a random entry on the
same screen by +0.325 R at t = +2.08. Full workings in
[What the test found](#what-the-test-found).

That verdict depends entirely on the moving-average gate. **Without it the
same strategy fails** — +0.175 R, one half carrying the other, and
indistinguishable from random. Read the ablation before trusting any of it,
and note that 136 trades is a third of what `LLReclaim`'s validated setup
rests on.

---

## Commands

```bash
python3 dow.py backtest --grid                                   # every stop x target pair
python3 dow.py backtest --stop dow_swing_low --target rr3.0      # the headline pair
python3 dow.py backtest --ablate                                 # does each condition earn its place?
python3 dow.py backtest --control --seeds 25                     # vs random entry on the same screen
python3 dow.py backtest --split                                  # both halves of the period, separately
python3 dow.py backtest --no-daily-smas                          # drop the daily moving-average gate
python3 dow.py backtest --no-dow                                 # drop the downtrend test, keep the swing high
python3 dow.py excursion                                         # how far losers ran before turning round
python3 dow.py scan                                              # names that broke out today
python3 dow.py scan --all                                        # also the armed-but-unbroken ones
python3 -m pytest tests/ -q                                      # 69 tests, no network
```

| flag | meaning |
|---|---|
| `--index`, `--symbol` | universe (default `fno`) or specific names |
| `--limit-symbols N` | first N only, for a quick look |
| `--stop` | `dow_swing_low` \| `breakout_low` \| `wk_bc` \| `mth_bc` \| `atr2` |
| `--target` | `wk_r1..r3` \| `mth_tc` \| `mth_r1..r3` \| `rr1.0` \| `rr2.0` \| `rr3.0` |
| `--smas` | averages the close must clear, default `20,50,200`; `--smas ""` turns the gate off |
| `--no-hourly-smas` / `--no-daily-smas` | drop one timeframe's moving-average gate |
| `--max-risk` | skip entries whose stop is further than this % below |
| `--max-hold` | close after N hourly bars; 0 = no cap |
| `--monthly-on-daily-close` | read the monthly gate off yesterday's daily close, not the hourly |
| `--seeds` | random draws for `--control`, default 5 |
| `--from`, `--to` | restrict the period |
| `--sort` | rank the grid by `exp_r` \| `t` \| `pf` \| `net_pct` \| `n` |
| `--refresh` / `--no-refresh` | *(scan)* force a fetch, or read the cache as it is |

`scan` refreshes the `1d` and `60m` caches when it finds them behind, through
CPR's auto-refresh, which runs LLReclaim's fetcher. A stale cache computes
perfectly correct levels from the wrong bar, which looks exactly like a right
answer; it has produced four wrong watchlists in this repo already.

---

## What the test found

F&O universe, 210 symbols, **2023-12 → 2026-12** — the hourly cache starts in
Dec 2023, so three years is the whole testable window. Costs are delivery rate:
0.222% round trip plus 0.05% slippage a leg.

**136 breakouts** with every gate on; 374 before the moving-average gate was
added. An earlier read-only probe said 463 even without the SMAs; it armed
each level on the session its pivot was *confirmed* rather than the session
after, and that one-bar lookahead was worth 19% of the sample.

### The grid

45 pairs. `dow_swing_low / rr3.0` tops it on both expectancy and t:
**+0.356 R, t = +2.30, PF 1.66** over 136 trades, max drawdown 20.6 R. No CPR
target beat the plain R-multiples by more than noise — the same conclusion
`CPR/backtest` reached, so twice now: **target distance is what moves the
result, not which named level supplies it.**

### The ablation, which is where the work is

Exits held at `dow_swing_low / rr3.0`:

| variant | n | exp R | t | PF | vs full |
|---|---|---|---|---|---|
| **full setup** | **136** | **+0.356** | **+2.30** | **1.66** | — |
| no weekly CPR | 136 | +0.356 | +2.30 | 1.66 | +0.000 |
| no hourly SMA gate | 145 | +0.345 | +2.29 | 1.45 | −0.011 |
| no monthly CPR | 164 | +0.282 | +2.02 | 1.62 | −0.074 |
| no Dow downtrend | 1052 | +0.192 | +3.54 | 1.43 | −0.164 |
| neither SMA gate | 333 | +0.173 | +1.87 | 1.31 | −0.183 |
| **no daily SMA gate** | **299** | **+0.161** | **+1.67** | **1.36** | **−0.195** |
| no gates at all | 588 | +0.148 | +2.07 | 1.29 | −0.208 |

- **The daily moving-average gate is the single most valuable condition.**
  Removing it more than doubles the trade count and more than halves the
  expectancy.
- **The hourly one is nearly inert** — 9 extra trades, −0.011 R. A bar that
  has just broken a daily swing high is almost always already above its
  hourly averages. Keep it if you like; it is not what is working.
- **The weekly CPR gate is inert.** Not "weak" — *identical*, to three
  decimals, on an identical trade count. A stock breaking a daily swing high
  is always already above its weekly CPR. Step 2's CPR half is one filter,
  not two.
- **The moving-average gate rescued the Dow condition.** Measured without
  the SMAs, dropping the downtrend requirement *doubled* expectancy — the
  Dow test was the most expensive thing in the strategy. With the SMAs on it
  reverses: dropping it costs −0.164 R. The two interact, and neither is
  worth judging alone. "Above all three daily averages" plus "no trend
  requirement" is plain momentum continuation; plus "daily downtrend" it is a
  pullback inside a larger uptrend that has started to turn, which is a far
  more specific thing.

### The control, which settles it

Random entries drawn from the *same armed sessions* that pass the *same
gates*, with the *same stop reference* and the *same exits*. The only thing
removed is the break itself.

| | setup | random (pooled) | trigger worth | t on the difference |
|---|---|---|---|---|
| **with the SMA gate** | **+0.356 R (n=136)** | **+0.030 R** | **+0.325 R** | **+2.08** |
| without it | +0.175 R (n=333) | +0.075 R | +0.100 R | +1.02 |
| without it, no Dow | +0.406 R (n=1356) | +0.340 R | +0.066 R | +1.21 |

25 draws, all 25 beaten. Only **9% of the setup's return is what the screen
and the market paid without the trigger** — against 84% for the no-Dow
variant, which was a wide stop, a 3R target and a rising F&O market rather
than a breakout.

The split agrees. First half +0.420 R (t = +1.61, n = 55), second half
+0.312 R (t = +1.63, n = 81) — **both halves positive and significant on
their own**, and unusually close to each other.

### How far losers ran first (`dow.py excursion`)

Of the 75 trades that ended at the stop, measured as the highest high between
the entry fill and the exit:

| | MFE % | net of costs | in R |
|---|---|---|---|
| minimum | −0.05 | −0.32 | −0.00 |
| 25th | +1.43 | +1.15 | 0.15 |
| **median** | **+3.70** | **+3.43** | **0.39** |
| 75th | +8.18 | +7.90 | 0.75 |
| maximum | +33.43 | +33.14 | 2.47 |

Only 5 of 75 (7%) never showed a net profit at all, so the honest minimum is
roughly **zero** — but the median loser was up 3.7% before it turned, and a
quarter of them were up more than 8%.

That looks like an argument for a breakeven stop. It is not:

| arm at | losers rescued | winners truncated | exp R | vs now |
|---|---|---|---|---|
| 0.5 R | 39 | 28 | +0.125 | −0.231 |
| 1.0 R | 16 | 12 | +0.243 | −0.113 |
| 1.5 R | 9 | 6 | +0.316 | −0.039 |
| 2.0 R | 5 | 2 | +0.349 | −0.006 |

Every arming level loses money, and the tighter the worse. Roughly three
winners get cut for every four losers saved, and the winners were worth 3 R
while the rescues are worth a little under zero — breakeven still pays the
round-trip toll. The median winner reaches 3.00 R at its best, so this is a
strategy whose edge lives in letting the good ones run, and any rule that
interrupts that pays for itself out of the wrong pocket.

### What to hold against it

- **n = 136.** `LLReclaim`'s validated reclaim rests on 777. Three years is
  the whole testable window, because the hourly cache starts in Dec 2023.
- **One regime.** The window is a rising F&O market throughout. The control
  handles much of that objection and does not remove it.
- **Best of 45 pairs.** `dow_swing_low / rr3.0` also ranks first by t and is
  the structurally obvious pair, which helps, but it is still a selected one.
- The median stop is **9.8% wide**. That is correct Dow placement and it is
  a lot of room; `--max-risk` tightens it, untested so far.

**Worth testing next:** `--max-risk` against that 9.8% stop, whether the
weekly CPR gate can simply be dropped (it does nothing), and the short side,
which this measures none of and which a three-year bull market flatters
least.

---

## Design

```
LLReclaim/data/bars ──> CPR (bars, cache, CPR maths, derived W/M, refresh)
                   └──> LLReclaim (PivotDetector, SwingStructureTrend, Atr)
                                        │
                        DowBreakout ────┘──> CPR/backtest/engine.run()
                        (structure, gates, exits)   (fills, gaps, costs)
```

This project owns **no data, no cache, no fetcher and no simulator**. It adds
`structure.py` — when is a reversal armed, and at what level — plus the two
gates and the exit menu, and injects them into CPR's engine through its
`Rules` seam.

### `structure.py` serves both directions; only one is measured

`armed_levels(..., side="short")` reads the same structure upside down: an
**uptrend** of higher highs and higher lows, armed at the most recent confirmed
swing **low**, whose break downward says Dow has turned. `SwingStructureTrend`
already had `is_uptrend()`, so the mirror needed no new structure logic.

Both sides watch the **same two pivots** — only which is the trigger and which
is the stop changes — so `Armed` stores `high` and `swing_low` under their
literal names on both sides and the `trigger`/`stop` properties do the
interpreting. Storing a low in a field called `high` is the sort of quiet
mislabel this toolchain keeps paying for.

The part that needed care is the **re-arm pivot**. On the long side a new swing
high is a fresh untraded level; on the short side it is a new swing *low*. Bump
`level_id` on the wrong one and a level the caller has already filled re-arms
behind its back — the same trade-count inflation the disarm rule exists to
prevent, but harder to see, because the levels themselves stay correct.

**Everything measured in this README is the long side.** The short side exists
because ScannerApp asks for a Dow breakdown watchlist; it has tests for its
shape and no backtest, no ablation and no control behind it. That seam is the only change made outside this folder (~15 lines
in `CPR/backtest/engine.py`, default behaviour unchanged, CPR's 107 tests
still pass).

Paths to both projects are in `config/settings.yaml`, so moving either fails
loudly instead of surfacing as a `ModuleNotFoundError`.

**Anti-lookahead guards**, each with a test that fails if broken:

| guard | where |
|---|---|
| a pivot is reported only once `strength` bars have closed past it | `PivotDetector`, inherited |
| a level confirmed at session D's close is usable from **D+1** | `structure.armed_levels`, via `_shift_one_session` |
| daily ATR and daily SMAs are shifted the same way | `data.daily_atr`, `data.daily_sma_map` |
| weekly and monthly CPR come from the last **finished** period | `cprscan.indicator.last_completed`, inherited |
| fills are the next bar's **open**; gaps fill at the open, not the level | `CPR/backtest/engine.py`, inherited |

The strongest of these is stated as an invariant rather than an example:
computing on the first *k* bars must agree with computing on all of them, for
every session up to the *k*th. Any peek forward breaks it.

One more guard is about the *control* rather than the data. `tests/test_control.py`
asserts that the random-entry pool obeys every gate the entry obeys. It exists
because adding the moving-average gate broke exactly that: `control.py` had
its own copy of the screen, fell a gate behind, and drew random entries from a
pool the real setup could never have entered — which makes the control easy to
beat and the comparison worthless, with no error anywhere. There is now one
definition, `strategy.gates_pass`, and two callers.

---

**Nothing here is financial advice.**
