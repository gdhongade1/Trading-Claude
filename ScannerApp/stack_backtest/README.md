# Hourly full-stack long entry — backtest

Entry: an hourly candle **closes above the daily, weekly and monthly CPR and
above the 20/50/200 hourly SMA**, and the previous bar did not.
Target **1%**. Stop at the **latest confirmed hourly swing low**. Long only.

This is the `h_bull_full` scanner in `backend/app/registry.py` measured rather
than restated, so the result is about the board that is actually run.

```bash
cd ScannerApp
python3 -m pytest stack_backtest/tests/ -q
python3 -m stack_backtest.run                      # as specified
python3 -m stack_backtest.run --compare --split    # context + out of sample
python3 -m stack_backtest.run --symbol RELIANCE --trades
```

## The answer

212 F&O names, Dec 2023 → Dec 2026, **21,901 trades**:

| | value |
|---|---|
| win rate | **70.9%** |
| breakeven win rate needed | **79.9%** |
| expectancy | **−0.135R** per trade |
| t-statistic | **−25.6** |
| median stop distance | 2.87% |
| profit factor | 0.67 |

**The signal predicts direction and still loses money.** A 70.9% win rate is
high — price really does tend to rise after this condition. But the median swing
low sits 2.87% below the entry while the target is 1%, so each trade risks ~2.9
to make ~1 and needs a 79.9% strike rate to break even. It is 9 points short.

Stable under every variation tested:

| variation | expectancy |
|---|---|
| as specified | −0.135R |
| zero slippage (statutory costs only) | −0.095R |
| 1.5% target | −0.128R |
| 2% target | −0.116R |
| 3% target | −0.099R |
| every qualifying bar, not just crossings | −0.082R |
| first half (to Jun 2025) | −0.123R |
| second half (from Jun 2025) | −0.147R |

### Tightening the stop makes it worse, not better

The obvious fix is to take only setups whose swing low is close, improving the
reward:risk. It fails, and how it fails is the most informative result here:

| max stop distance | n | win% | needed | expectancy |
|---|---|---|---|---|
| 1.0% | 2,466 | 42.3% | 57.8% | **−0.432R** |
| 1.5% | 6,132 | 50.3% | 64.4% | −0.322R |
| 2.0% | 9,499 | 55.6% | 68.4% | −0.258R |
| 2.5% | 12,300 | 59.3% | 71.2% | −0.222R |
| no cap | 21,901 | 70.9% | 79.9% | −0.135R |

Win rate falls almost exactly as fast as the stop tightens. A stop 0.84% away is
inside the hour-to-hour noise and gets hit regardless of direction. That
relationship — payoff improving and win rate degrading in step, at every
distance — is the signature of a price series whose drift over the holding
period is too small to pay for the spread. There is no stop distance at which
this combination of entry and 1% target turns positive.

### The 3% target, tested on its own

Widening the target to 3% narrows the shortfall from 9 points to 2.5 — the best
configuration found — but does not close it:

| | 1% target | 3% target |
|---|---|---|
| trades | 21,901 | 14,126 |
| win rate | 70.9% | 53.2% |
| breakeven needed | 79.9% | 55.8% |
| shortfall | −9.0 pts | **−2.5 pts** |
| expectancy | −0.135R | **−0.099R** |
| profit factor | 0.67 | 0.90 |
| median hold | 5 bars | 13 bars |

Both out-of-sample halves stay negative (−0.077R, −0.121R). Capping the stop
fails here exactly as it does at 1% — 21.0% win rate at a 1% cap for −0.454R —
and the shortfall narrows monotonically as the stop *widens* (6.8 → 2.5 points).
Every lever points the same way: more room, less loss, never profit.

### Why: the win rate is geometry, not prediction

That pattern has one explanation, and it is testable. For a driftless random
walk the chance of touching the target before the stop is `stop / (stop +
target)` — pure geometry, no forecasting skill. Across 14 configurations
spanning targets of 1–3% and stops of 0.84–3.28%:

| target | filter | stop% | actual win% | coin-flip | edge |
|---|---|---|---|---|---|
| 1.0% | cap 1.0 | 0.84 | 42.3 | 45.7 | −3.4 |
| 1.0% | cap 2.0 | 1.46 | 55.6 | 59.3 | −3.7 |
| 1.0% | no cap | 2.87 | 70.9 | 74.2 | −3.3 |
| 2.0% | no cap | 3.12 | 60.3 | 60.9 | −0.6 |
| 3.0% | cap 1.0 | 0.85 | 21.0 | 22.1 | −1.1 |
| 3.0% | cap 2.0 | 1.48 | 32.2 | 33.0 | −0.8 |
| 3.0% | cap 4.0 | 2.33 | 43.5 | 43.7 | −0.2 |
| 3.0% | no cap | 3.28 | 53.2 | 52.2 | +1.0 |

**Mean deviation: −1.70 points.** The observed win rate tracks the coin-flip
prediction everywhere, and sits slightly *below* it almost throughout. The
70.9% hit rate at a 1% target was never evidence of a good signal — a 1% move
is simply more likely than a 3% move before a 2.87% adverse one. Change the
geometry and the win rate moves with it, exactly as arithmetic says it must.

The model assumes continuous paths, which real bars violate — 16% of trades
gapped through a level — so the fit being this tight is itself the finding.
**On this evidence the entry condition carries no measurable directional edge
over the horizon it is traded, and no (stop, target) pair rescues it.** What it
selects is strength that has already happened; what it does not do is predict
the next few percent.

A profitable use would have to come from somewhere this test does not reach: a
much longer horizon, a trailing rather than fixed exit, or the condition as a
filter on top of a separate edge — not from retuning these two numbers.

### Adding the 20-above-200 filter: no effect on edge

Requiring the 20 SMA to sit above the 200 SMA at entry — a trend-regime gate on
top of the price condition — is on by default (`--no-ma-aligned` removes it).

It removes 12–15% of trades and makes the result slightly worse:

| target | filter | n | stop% | win% | coin-flip | **edge** | exp R |
|---|---|---|---|---|---|---|---|
| 1.0% | on | 18,623 | 2.61 | 69.0 | 72.3 | **−3.3** | −0.151 |
| 1.0% | off | 21,901 | 2.87 | 70.9 | 74.2 | **−3.3** | −0.135 |
| 3.0% | on | 12,442 | 2.86 | 49.8 | 48.8 | **+1.0** | −0.125 |
| 3.0% | off | 14,126 | 3.28 | 53.2 | 52.2 | **+1.0** | −0.099 |

The win rate drops, but read the `edge` column instead: **identical to one
decimal place with the filter and without it**, at both targets. The filter
changes the geometry — an aligned stack means price has been trending, so recent
swing lows sit closer, tightening the median stop from 3.28% to 2.86% — and the
win rate follows that change mechanically. What it does not do is improve the
odds relative to the geometry it creates.

So the gate carries **no information**. It is not harmful as such; expectancy
worsens only because it trades a slightly worse stop-to-target ratio over fewer
trades. This is the same conclusion as the stop and target sweeps, reached by a
third independent route: the deviation from a coin flip is a property of this
entry, and tightening, widening and filtering all leave it where it was.

### Delaying the entry — and why it cannot buy the pullback

`--entry-delay N` waits N bars after the crossing before signalling; the fill is
always the bar after the one that signals, so `N=0` enters on bar 1 from the
crossing, `N=1` on bar 2, and so on. The condition must still hold when the
delayed bar signals, so a setup that fails during the wait is dropped rather
than entered late.

| target | entry bar | n | stop% | win% | coin-flip | **edge** | exp R |
|---|---|---|---|---|---|---|---|
| 1.0% | bar 1 | 18,623 | 2.61 | 69.0 | 72.3 | −3.3 | −0.151 |
| 1.0% | bar 3 | 15,690 | 2.69 | 70.1 | 72.9 | −2.8 | −0.137 |
| 1.0% | bar 5 | 14,659 | 2.92 | 71.3 | 74.5 | −3.2 | −0.125 |
| 3.0% | bar 1 | 12,442 | 2.86 | 49.8 | 48.8 | +1.0 | −0.125 |
| 3.0% | bar 3 | 11,024 | 2.96 | 50.8 | 49.7 | +1.1 | −0.112 |
| 3.0% | bar 5 | 10,268 | 3.30 | 53.0 | 52.4 | +0.6 | −0.097 |

Expectancy improves slightly and monotonically, and the edge over a coin flip
stays inside the same flat band — no trend, nothing crossing zero. A fourth
independent route to the same answer.

**The mechanism is the opposite of the intuition.** Waiting is supposed to buy a
pullback nearer the stop, improving the reward:risk for free. Measured against
the crossing close, it does the reverse:

| entry bar | median | mean |
|---|---|---|
| bar 1 | +0.000% | +0.000% |
| bar 2 | +0.094% | +0.212% |
| bar 3 | +0.233% | +0.432% |
| bar 4 | +0.344% | +0.617% |
| bar 5 | +0.457% | +0.778% |

Every delay buys **above** the crossing close, monotonically — and the median
stop widens from 2.61% to 2.92% to match. The reason is the "still holds"
requirement: a setup that pulls back stops satisfying the condition and is
discarded, so the only setups left to enter late are the ones that kept going.
A delay on this condition is structurally a **continuation** entry, and it
cannot be a pullback entry however long you wait.

Testing the pullback idea properly needs a different order type — a limit at or
below the crossing close, good for N bars — which is a fill model the engine
does not have (it fills at the next open, or at the stop/target levels). That
would be new code here rather than a new flag.

### The tight picture: the only filter that moves anything

`--max-sma-spread PCT` enters only when the SMAs sit within PCT of each other,
measured `(highest − lowest) / lowest × 100` — the same arithmetic as `_squeeze`
in `backend/app/registry.py`. Default 0 (off), because no threshold has been
shown to pay.

Not copied from `_squeeze`: its requirement that price sit *inside* the band.
That function hunts a coil that has not yet broken, whereas this entry demands a
close above all three SMAs, so price is always above the cluster. Carrying it
over would make filter and entry mutually exclusive and silently yield zero
trades — indistinguishable from a strategy that never fires.

At entry the spread has a median of 4.25% (p5 0.84%, p90 10.49%), so thresholds
of 0.5–5% genuinely discriminate. At the 3% target:

| spread | n | stop% | win% | coin-flip | **cf** | **edge** | PF | exp R | t |
|---|---|---|---|---|---|---|---|---|---|
| ≤0.5% | 410 | 2.24 | 46.3 | 42.7 | **+3.6** | −0.6 | 1.00 | −0.120 | −1.80 |
| ≤0.75% | 800 | 2.35 | 46.6 | 43.9 | **+2.7** | −1.5 | 0.95 | −0.133 | −2.95 |
| ≤1.0% | 1,258 | 2.47 | 49.1 | 45.2 | **+4.0** | −0.1 | 0.99 | −0.107 | −2.88 |
| ≤2.0% | 3,189 | 2.57 | 47.6 | 46.1 | +1.5 | −2.5 | 0.90 | −0.138 | −6.09 |
| ≤3.0% | 4,820 | 2.67 | 48.3 | 47.1 | +1.2 | −2.7 | 0.88 | −0.128 | −7.04 |
| ≤5.0% | 7,512 | 2.73 | 48.6 | 47.6 | +1.0 | −2.9 | 0.87 | −0.125 | −8.65 |
| off | 12,442 | 2.86 | 49.8 | 48.8 | +1.0 | −2.8 | 0.87 | −0.125 | −11.37 |

**Two columns, two questions — conflating them is easy and was done once here.**
`cf` asks whether the entry beats a coin flip at its geometry, costs excluded.
`edge` asks whether it clears the bar that makes money, costs included.

On `cf` this is the **first and only filter to move the needle**: a flat +1.0
across the stop sweep, the target sweep, the 20-above-200 gate and the entry
delay, rising to **+2.7 to +4.0** once the cluster is inside 1%. Three
independent tight buckets all show it. That is real information — compression
before expansion is doing something the other filters were not.

It is still not enough to trade. Profit factor reaches 0.99–1.00 and net P&L
reaches zero, but expectancy stays negative at every threshold, and the
information gained (~3 points of win rate) is about the size of the round-trip
cost it has to pay. Pushing to a 4% target gives the best full-sample figures
found anywhere here — 1,231 trades, PF 1.01, net +12% — and the split halves it
into **PF 1.07 then PF 0.95**, disagreeing in sign, with t of −1.34 and −1.66.

**Verdict: suggestive, not established.** The gradient is consistent enough to
be worth more work, and the samples are too small to resolve a one-point edge —
tightening to ≤1% leaves 1,231 trades across three years, ~615 a half. Resolving
it needs either more history than the cache holds, or the same filter tested on
daily bars, where compression has more room to mean something and three years
buys far more independent setups per unit of noise.

## The daily timeframe

`--timeframe 1d` trades the daily series instead: the same condition, with SMAs
and swing lows measured on daily bars, matching `d_bull_full` in the scanner
registry. The daily cache runs **2012-02-08 → 2026-12-17** — 3,664 bars against
the 60m cache's 5,214 over three years, so five times the span.

These are different strategies, not one at two resolutions: 200 daily bars is
nearly a year where 200 hourly bars is about 28 sessions. The median swing low
also sits **9.87%** below entry rather than 2.87%, so a 3% target is 0.30R and
the win rate has to be near 78% before costs.

### The aggregate looks like the first real edge. It is not.

| | value |
|---|---|
| trades | 23,157 |
| win rate | 77.5% |
| expectancy | **+0.012R** |
| t | **+2.92** |
| profit factor | **1.14** |
| net | +6,124% |

Positive, significant, and both split halves positive (+0.018 and +0.007). After
four negative results that reads like the answer. Two checks say otherwise.

**Sliced by era, the edge is a regime:**

| window | n | win% | cf | exp R | t | PF |
|---|---|---|---|---|---|---|
| 2012–2016 | 5,618 | 77.5 | +0.6 | +0.015 | +1.76 | 1.13 |
| 2017–2020 | 5,551 | 78.0 | +1.7 | +0.018 | +1.96 | 1.21 |
| 2021–2023 | 6,429 | 80.4 | +3.3 | **+0.049** | **+6.65** | 1.34 |
| 2024–2026 | 5,559 | 73.7 | −2.5 | **−0.038** | **−4.14** | 0.92 |

The result is carried by 2021–2023 and is firmly negative in 2024–2026. Run over
the same window as the hourly test (from 2023-12-06) the daily strategy gives
−0.030R at t = −3.38, PF 0.95, and `cf` of **−1.8** — below a coin flip.

**And the universe is survivorship-biased.** The 218 names are today's F&O
constituents, tested back to 2012. Membership is granted to stocks that have
already grown and stayed liquid, so a long-only strategy run on them over the
2010s is partly backtesting a list of known winners. The bias loads onto exactly
the early periods that show the gain, and it cannot be removed from this cache —
fixing it needs historical F&O constituent lists, which are not held here.

So the daily timeframe does not rescue the strategy. It reproduces the market's
own direction over a rising decade, on a universe selected for having risen.

### Compression on daily: the same signature, independently

| spread | n | win% | **cf** | exp R | t | PF |
|---|---|---|---|---|---|---|
| ≤1.0% | 246 | 69.5 | +0.8 | −0.035 | −0.78 | 1.01 |
| ≤2.0% | 797 | 72.8 | **+3.0** | +0.024 | +0.94 | 1.12 |
| ≤3.0% | 1,576 | 73.1 | **+2.5** | +0.017 | +0.92 | 1.07 |
| ≤5.0% | 3,503 | 74.1 | +1.9 | +0.020 | +1.56 | 1.11 |
| ≤8.0% | 6,530 | 74.7 | +1.6 | +0.011 | +1.25 | 1.10 |
| off | 23,157 | 77.5 | +0.8 | +0.012 | +2.92 | 1.14 |

`cf` climbs from +0.8 to +3.0 as the cluster tightens — the same gradient, the
same magnitude, on a different timeframe over a different fifteen years. Two
independent confirmations that moving-average compression carries information
the other three filters did not.

It still does not convert into return. Expectancy is flat across the sweep and
significance collapses as the sample shrinks (t from +2.92 to under 1). The
filter buys a better coin flip and pays for it in trade count.

### Daily, tight picture, stop at the candle low or the 200 SMA, 2% target

`--stop low_or_200` places the stop at whichever of the signalling candle's low
and the slowest SMA is **farther** from the entry. Both sit below it by
construction — the entry needs a close above every average, and a bar's low
cannot exceed its close — so farther means the lower price. (`low_or_200_near`
is the same two levels read the other way, for contrast.)

```bash
python3 -m stack_backtest.run --timeframe 1d --target pct2.0 \
    --stop low_or_200 --max-sma-spread 3.0
```

| tight | n | win% | risk% | exp R | PF | t |
|---|---|---|---|---|---|---|
| ≤1% | 264 | 65.5 | 3.68 | −0.049 | 0.97 | −0.85 |
| ≤2% | 903 | 69.0 | 4.39 | −0.022 | 0.99 | −0.77 |
| ≤3% | 1,847 | 70.8 | 4.84 | −0.009 | 0.99 | −0.41 |
| ≤5% | 4,176 | 74.6 | 6.03 | +0.014 | 1.04 | +0.86 |
| ≤8% | 7,667 | 78.0 | 7.85 | +0.009 | 1.06 | +0.94 |
| off | 23,673 | 87.3 | **18.20** | +0.019 | **1.37** | +5.57 |

**What the tight filter does here is control risk, not add edge.** Unfiltered,
the 200 SMA sits a median 18.20% below entry, which against a 2% target is
0.11R — unusable. Tightening the cluster drags the 200 SMA up towards price and
the stop with it, to 4.84% at ≤3%. That is a genuine, mechanical use for the
filter that the earlier tests could not show, and it is the best argument for
it so far.

The configuration itself is **flat**: at ≤3% it is PF 0.99 over 1,847 trades,
with both split halves flat (+0.004 and −0.023). In the current regime it is
clearly negative — from 2024, PF 0.82 at ≤3% and 0.80 at ≤5%, t of −2.38 and
−2.08.

**The unfiltered row is a trap, and it is the one that looks best.** PF 1.37 at
t = +5.57 comes from winning 2.00% about 87% of the time and losing a mean
10.22% when stopped, with a 117R peak-to-trough. It sells tail risk. Worse, it
is the configuration *most* exposed to the survivorship problem: its profit is
the wide stop rarely being hit, and a universe of today's F&O constituents has
had removed from it precisely the names that would have blown through an 18%
stop. Do not read that row as an edge.

#### A reporting limitation this rule exposed

`be%` and `cf` both compare the win rate against **one median stop width**. That
is fair for the swing-low rule, whose stops cluster inside a point. It is not
fair for `low_or_200`, whose stops run from under 5% to over 40% — and the width
is not independent of the outcome: a tight stop is likelier to be hit, so the
losers are systematically the narrow-stopped trades (median 12.2% against the
winners' 19.0%) and the median *overstates* the loss actually taken. That is why
`cf` reads −2.8 while the rule is genuinely positive in absolute P&L.

`run.py` now prints a NOTE whenever p75/p25 of stop width exceeds 2×, saying so
and pointing at `exp R` and `net%`, which are measured per trade and stay
correct. The lesson generalises: a single-number risk summary is only safe when
risk is actually single-numbered.

### Marubozu breakout + a tighter picture: the frequency wall

`--marubozu FRAC` requires the crossing candle to be a bullish marubozu — body
at least FRAC of its range, so it opened near its low and closed near its high.
`--stop crossing_low` puts the stop below that candle's low. Tested on daily
with a 2% target and the cluster tightened to 1–2%.

Zero range returns None rather than a perfect body: real data contains frozen
sessions where open = high = low = close, and dividing by zero range would score
the flattest possible candle as an ideal marubozu.

| marubozu | tight | n | win% | cf | exp R | t | PF |
|---|---|---|---|---|---|---|---|
| ≥0.7 | ≤1.0% | 82 | 56.1 | −2.3 | −0.100 | −0.91 | 0.96 |
| ≥0.7 | ≤2.0% | 277 | 60.6 | +1.0 | −0.050 | −0.80 | 0.96 |
| ≥0.8 | ≤1.0% | 40 | 60.0 | −0.1 | +0.015 | +0.09 | 1.28 |
| ≥0.8 | ≤2.0% | 147 | 66.0 | +5.1 | +0.016 | +0.21 | 1.12 |
| ≥0.9 | ≤1.0% | 8 | 62.5 | +6.1 | +0.128 | +0.33 | 1.51 |
| ≥0.9 | ≤2.0% | 25 | 64.0 | +5.2 | −0.199 | −0.92 | 0.80 |

**Every t-statistic is between −0.92 and +0.33.** Nothing here is
distinguishable from zero. The PF 1.51 row is eight trades in fifteen years.

#### The frequency wall

Over ~773 weeks and 218 symbols:

| marubozu | tight | trades | per week | in practice |
|---|---|---|---|---|
| ≥0.7 | ≤2.0% | 277 | 0.36 | 1 per 3 weeks |
| ≥0.8 | ≤2.0% | 147 | 0.19 | 1 per 5 weeks |
| ≥0.8 | ≤1.0% | 40 | 0.05 | 1 per 19 weeks |
| ≥0.9 | ≤1.0% | 8 | 0.01 | 1 per 97 weeks |

The goal is **4–5 trades a week**. These deliver between 1 every 3 weeks and 1
every 97 weeks — short by a factor of 12 to 450, across the entire F&O universe.
These filters are not selective; they are empty.

#### And the goal's own arithmetic does not close

Five trades a week at a 2% target, a ~3% stop and 0.32% round-trip cost:

| to net per week | win rate required |
|---|---|
| 2.0% | **74.4%** |
| 2.5% | **76.4%** |
| 3.0% | **78.4%** |

Observed across the grid: **56–66%**, on samples too small to measure. So the
target return needs a ~75% win rate at 5 trades a week, and every filter that
pushes the win rate up removes most of the trades. That is the tension the whole
project keeps running into, now visible in one place: on this entry, selectivity
and frequency trade off against each other roughly one-for-one, while `cf` —
the thing that would have to improve for the trade-off to be worth making —
barely moves.

## Weekly: the best result here, and what it is not

`--timeframe 1wk` trades the weekly series, 776 bars per symbol derived from the
daily cache, 577 with a full 200-week SMA. A 200-week average needs ~3.9 years,
so usable signals effectively start in 2016 — a ten-year test, not fifteen.

Weekly bars are stamped with their **Monday**. Both period CPRs therefore
resolve to the week before, and the daily CPR to the Friday before — all three
knowable before the week being traded opened, which is more conservative than
the daily board rather than less.

**Marubozu ≥0.7, stop below the marubozu low, 3% target, no cluster filter:**

| | value |
|---|---|
| trades | 3,113 — **4.0 per week** |
| win rate | 70.2% |
| expectancy | **+0.045R** |
| t | **+2.83** |
| profit factor | **1.12** |
| net | +876% |
| median hold | **1 week** |
| halves | +0.032R (PF 1.07) / +0.057R (PF 1.17) |

Both out-of-sample halves positive, significance on the full sample, and the
trade rate lands exactly on the 4–5 a week asked for. By era: flat in 2012–2016
(sparse, SMA warming), **+0.090R at t = +2.78** in 2017–2020, **+0.057R at
t = +2.09** in 2021–2023, **flat at PF 1.02** in 2024–2026. Unlike the daily
configuration it is not *negative* in the current regime, merely flat.

Tightening the cluster raises the per-trade figures and destroys the sample, as
everywhere else: ≤5% gives PF 1.95 on 61 trades at t = +1.79 — 0.08 trades a
week, not measurable.

### Three reasons not to size up on it

**It does not beat a coin flip.** `cf` is −1.4 — the win rate is *below* what the
geometry alone gives. The positive expectancy comes from the payoff structure
and gap skew, not from the entry predicting direction.

**30.3% of trades fill on a gap**, lopsidedly: 26% exit by gapping *through* the
target against 4% through the stop. On weekly bars gaps are large, and a 4:1
favourable skew is what a rising market looks like rather than what an edge
looks like. It is also the part least likely to repeat.

**Survivorship is unaddressed and material.** 203 of 218 names qualified, the 15
excluded being recent listings. A long-only weekly strategy over 2016–2026 on
today's F&O constituents remains partly a list of known winners.

### What it actually returns

+876% summed over 3,113 trades is **+0.28% average per trade**. At four trades a
week with capital split across four concurrent slots that is roughly **0.3% a
week**, not 2–3%. Reaching 2–3% weekly needs about ten times this per-trade
edge; nothing here comes close, and the configurations that *look* like they
might are the ones with 8 to 60 trades in a decade.

## Nifty 500: the result holds, and then the years break it

`--index nifty500` runs the same weekly configuration over 496 names (408 after
88 are refused for thin history) instead of the 218 F&O constituents.

| | F&O (218) | Nifty 500 (496) |
|---|---|---|
| trades | 3,113 | **5,420** |
| per week | 4.0 | **7.0** |
| win rate | 70.2% | 69.6% |
| expectancy | +0.045R | **+0.031R** |
| t | +2.83 | **+2.61** |
| PF | 1.12 | 1.09 |
| cf | −1.4 | **−4.0** |
| halves | +0.032 / +0.057 | +0.028 / +0.033 |

It survives the universe change: still positive, still significant, both halves
positive, and the trade rate rises to 7 a week. It is also **weaker per trade**
on the broader list, and `cf` falls from −1.4 to −4.0. That direction is itself
evidence — part of what looked like edge on the F&O names was the F&O names,
which are the larger, more liquid, already-successful end of the market.

### Year by year, which is the view that matters

| year | n | win% | exp R | t | PF | net% |
|---|---|---|---|---|---|---|
| 2016 | 376 | 70.2 | +0.013 | +0.32 | 1.01 | +13 |
| 2017 | 518 | 76.4 | +0.145 | +3.84 | 1.62 | **+575** |
| 2018 | 275 | 64.7 | −0.043 | −0.81 | 0.86 | −111 |
| 2019 | 246 | 67.5 | −0.005 | −0.09 | 0.96 | −22 |
| 2020 | 191 | 74.9 | +0.161 | +2.39 | 1.53 | +222 |
| 2021 | 524 | 68.9 | +0.033 | +0.89 | 1.16 | +245 |
| 2022 | 522 | 64.8 | −0.080 | −2.14 | 0.74 | −437 |
| 2023 | 779 | 78.6 | +0.182 | +5.95 | 1.88 | **+1162** |
| 2024 | 794 | 65.2 | −0.030 | −1.00 | 0.89 | −262 |
| 2025 | 625 | 67.2 | −0.035 | −0.98 | 0.84 | −281 |
| 2026 | 548 | 65.7 | −0.007 | −0.19 | 1.08 | +124 |

Six profitable years against five losing ones — and:

- the two best years, **2023 (+1162%) and 2017 (+575%), total +1737%**;
- **all nine other years combined come to −509%**;
- the last three years come to **−419%**.

Remove two years out of eleven and the strategy loses money. That is not an
edge with variance around it; it is a long-only momentum strategy that pays in
strongly trending years and bleeds in the rest, which is why the aggregate
t-statistic of +2.61 is misleading — it treats 5,420 trades as independent when
they are overwhelmingly driven by a handful of market-wide moves.

## The swing-high breakout, and what "best setups" turned out to mean

The last variant tested. Daily bars, Nifty 500. Let price cross all three CPRs
and all three SMAs, let it **form a swing high**, then enter on the break of
that swing high; stop below the swing high, 2% target. Requirement attached to
it: **4–5 trades a week, choosing the best setups.**

```bash
python3 -m stack_backtest.run --timeframe 1d --index nifty500 \
        --target pct2.0 --stop swing_high --swing-breakout
```

The entry is a genuine change rather than a reparameterisation. `--swing-breakout`
requires a confirmed swing high (strength 3, so knowable at least three bars
late), a close above it, and that the **previous** close was not already above
that same level — the level has to actually break on this bar. `require_cross`
is not consulted in this mode: the stack condition is what allows the swing high
to count, and the break is the trigger.

### Taking every signal

```
stop          target        n   win%    be%   edge     cf   exp R      t    PF  risk%     net%  amb%
swing_high    pct2.0    26724   47.0   54.8   -7.8   -2.2  -0.262 -13.44  0.81   1.93    -7390   3.8
```

This is the **first configuration in the whole project where reward:risk exceeds
1** — a 2% target against a 1.93% median stop is 1.03R, which is what moving the
stop from a swing *low* up to the swing *high* buys. It is also the most
decisively losing one: −0.262R per trade, t = −13.44, both out-of-sample halves
negative (−0.193 and −0.331).

The reason is in the exit counts, not the win rate:

```
not taken: gapped_through_stop 1661
exits:     target 34%, gap_target 33%, stop 25%, gap_stop 20%
gapped through a level: 45.1%
```

A stop placed just under a swing high sits roughly one daily range below the
entry. Indian equities gap over that distance constantly: **one trade in five
exits by gapping through the stop**, filling below it, and another 1,661 setups
never open because the next bar's open is already past the stop. The 1.03R the
geometry promises is not the 1.03R that gets paid — gap fills make the realised
loss larger than the planned one, on a fifth of all trades.

### "Best setups" — the ranking is the whole result

`--per-week N` keeps the N best setups in each ISO week and discards the rest.
The first definition of "best" tried was the obvious one, **tightest stop** (best
reward:risk):

```
          stop        target      n   win%    be%     cf   exp R      t    PF  risk%    net%
top 5/wk  swing_high  pct2.0   3567   29.8   28.3  +10.5  -0.881  -7.26  0.65   0.48   -1449
top 10/wk swing_high  pct2.0   6875   32.7   34.1   +6.8  -0.670  -9.86  0.65   0.70   -3078
top 20/wk swing_high  pct2.0  12524   37.1   41.3   +3.1  -0.472 -11.92  0.67   1.03   -5589
all       swing_high  pct2.0  26724   47.0   54.8   -2.2  -0.262 -13.44  0.81   1.93   -7390
```

**Selecting the best-looking setups made the result three times worse.** This is
worth stating plainly because the `cf` column says the opposite: it climbs to
+10.5, its best value anywhere in this project, exactly where expectancy
collapses to −0.881R. The filter is selecting for a 0.48% stop — 4R of target
against a quarter of a daily range — which is precisely the stop width the gap
distribution annihilates. `cf` assumes a stop that gets honoured at its price.
These do not.

So the ranking was inverted — **widest stop**, i.e. the most room beyond the gap
distribution:

```bash
python3 -m stack_backtest.run --timeframe 1d --index nifty500 \
        --target pct2.0 --stop swing_high --swing-breakout --per-week 5 --rank wide
```

```
          stop        target      n   win%    be%     cf   exp R      t    PF  risk%    net%
top 5/wk  swing_high  pct2.0   3567   58.3   76.7  -15.5  -0.158  -8.10  0.82   5.63   -1302
top 10/wk swing_high  pct2.0   6875   55.7   72.1  -12.9  -0.162  -7.95  0.82   4.37   -2279
top 20/wk swing_high  pct2.0  12524   52.3   66.3   -9.8  -0.234 -11.73  0.79   3.28   -4435
```

Gap exits fall from 20% to 9% and ambiguous bars from 3.8% to 1.8%, confirming
the diagnosis. Expectancy improves from −0.881R to −0.158R. **It is still
negative, and now the informational deficit is at its largest anywhere in this
project: 58.3% actual against 76.7% needed, −18.4 points, t = −8.10.** A 2%
target against a 5.6% stop is 0.36R, so a high win rate is mandatory, and the
signal delivers nowhere near it.

Both rankings lose, in opposite ways, and the honest reading is that neither is
wrong about selection — the signal has no edge to select from. Ranking by
reward:risk picks trades the gaps destroy; ranking by gap-resistance picks trades
whose geometry cannot pay. The 4–5 trades a week are available (3,567 trades over
713 weeks is exactly 5), but at −1,302% cumulative rather than the +2–3% a week
they were meant to produce.

### On the weekly cap itself

`best_per_week` filters *completed* trades, which is an approximation and is
documented as one in `run.py`. A live 5-a-week rule would have to choose at the
moment each signal fires, without knowing which setups the rest of the week will
bring. The backtest version chooses with hindsight over the whole week, so it is
**more favourable than the live rule**, not less. That matters for reading the
numbers above: a real implementation does worse than these.

**This is where the project stops.** The entry condition — on hourly, daily and
weekly bars; with swing-low, candle-low, 200-SMA and swing-high stops; at 1%
through 6% targets; filtered by MA alignment, delayed entry, SMA compression and
marubozu bodies; and selected both for and against reward:risk — reduces to a
position in the Indian market's own direction. Nothing found here separates it
from that.

## How it is built

Nothing in `CPR/`, `LLReclaim/`, `DowBreakout/` or `backend/` is modified. This
package imports them.

| imported | for |
|---|---|
| `CPR/backtest/engine.py` — `run`, `Rules`, `Costs` | next-bar-open fills, gaps, ambiguous bars, delivery costs |
| `CPR/backtest/data.py` — `levels_by_period`, `rolling_smas` | weekly/monthly CPR in force, streaming SMAs |
| `CPR/backtest/run.py` — `summarise` | the statistics table |
| `llreclaim/indicators/pivots.py` — `PivotDetector` | confirmed swing lows |
| `cprscan.cache` / `cprscan.indicator` / `cprscan.config` | bars, CPR arithmetic, the F&O universe |

`engine.py` owns the honesty: the signal is a **close**, so the fill is the
**next bar's open**; a bar opening beyond a level **gapped through it** and
fills at the open (16.0% of trades here); a bar spanning both stop and target
books the stop and is counted (`amb%`, 0.2% here, so the assumption carries
almost nothing).

### Why `stack_backtest` and not `backtest`

CPR already has a top-level package called `backtest`, and this code imports
`backtest.engine` from it. Two directories of the same name on `sys.path`
resolve by path order — a wrong-module import that still runs. The name is
different so the ambiguity cannot arise.

### The two places lookahead could have crept in

1. **Daily CPR.** `levels_by_period` raises for `1d`, so
   `daily_levels_by_session` does it here: a bar governs the session *after*
   it, never its own. The first session is absent and reads as a refusal.
2. **Swing lows.** `PivotDetector` has no batch API on purpose — a pivot at bar
   `i` with strength 3 is unknowable until `i+3` closes. It is streamed forward
   so `swing_lows[i]` only contains pivots bar `i` could have seen. The stop is
   therefore the last low confirmed **three bars ago or earlier**, not the
   lowest low since.

Both are pinned by tests that truncate the series at bar `i` and assert the
answer at `i` is unchanged — if later bars alter an earlier reading, something
read the future.

### One known imprecision, measured rather than assumed

The 1% target is computed from the **signal bar's close**, not from the fill.
The engine hands a target rule only the levels known at signal time, and the fill
price is not among them — so a percentage target cannot be measured from it
without modifying `engine.py`, which this package does not do.

Measured over 4,245 trades, the fill sits a mean **+0.046%** above the signal
close — which is almost exactly the 0.05% slippage, i.e. the underlying gap
between close and next open is near zero. The realised target is therefore about
**0.954% above the fill** rather than 1.000%.

That makes the result very slightly pessimistic. It is 4.6% of the target
against a 2.87% stop and a 9-percentage-point shortfall in win rate, so it
cannot account for the conclusion — but it is stated rather than buried, because
a reader checking a trade by hand will otherwise find the target does not match
`fill × 1.01` and reasonably wonder what else is off.

## Refusals are reported, never silent

- 6 of 218 symbols too thin to test (under 250 hourly bars, or no monthly CPR);
  named in the output rather than quietly dropped.
- A missing CPR or a warming-up SMA **refuses** the bar instead of passing on
  the remaining conditions.
- A swing low at or above the entry gives no stop below the fill; the engine
  books `no_valid_levels` rather than substituting a level the strategy never
  specified.
