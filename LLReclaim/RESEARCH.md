# LLReclaim — research log

Every measurement this project has made, kept because a refuted idea is only
useful if the refutation survives. Moved out of `README.md` on 2026-12-08 when
that file was cut back to a command reference; nothing here has been edited.

See `README.md` for how to run any of it.

---

## Current answer

- **Intraday (15m, 1H), long or short: no.** Costs exceed the move.
- **Daily, long, screened on swing structure, Nifty 500: yes.** +0.228 R per
  trade over 777 portfolio trades, t = +4.11, PF 1.35, net of honest delivery
  costs. The pattern beats a random-entry control in every one of four
  independent periods. See
  [the correction](#correction-the-daily-edge-is-real-and-it-is-the-pattern).

> **UNIVERSE CHANGED to Nifty 500, and the best filter changed with it.**
> Earlier versions of this README headlined `weekly_daily` on the Nifty 200
> (+0.145 R, t = +2.54). That pairing **breaks on the wider universe** — see
> the grid below — and the default is now `swing_structure`.

### The same pattern on D, W and M

```bash
python3 llr.py backtest --interval D      # daily
python3 llr.py backtest --interval W      # weekly
python3 llr.py backtest --interval M      # monthly
python3 llr.py scan --interval W          # live weekly setups
```

`D`, `W` and `M` are aliases for `1d`, `1wk` and `1mo`, accepted by every
command. **The timeframe also selects its preset** unless one is named —
without that, a weekly run would inherit the daily 15% risk cap and silently
refuse most weekly setups, which is exactly the quiet failure the presets
exist to prevent.

| interval | universe | window | n | win% | expectancy | t | PF | costs | verdict |
|---|---:|---|---:|---:|---:|---:|---:|---:|---|
| **D** | 495 | 2012→2026 | 779 | 43.1 | +0.226 R | +4.07 | 1.34 | 21% | PROFITABLE |
| **W** | 485 | **1997→2026** | 241 | 43.2 | +0.279 R | +2.90 | 1.49 | 10% | PROFITABLE |
| **M** | 435 | 1997→2026 | 43 | 62.8 | +0.815 R | +3.75 | 3.26 | **1.0%** | UNDERPOWERED |

**The edge strengthens with timeframe, and the cost column is why.** This is
the project's central finding generalised: the pattern works when the move is
large relative to the fixed toll. A monthly move is big enough that costs fall
to **1% of gross**, against 21% on daily and 94–194% intraday.

**But annualised return moves the other way**, because frequency collapses:
daily trades ~54 times a year, weekly ~8, monthly ~1.5. Per-trade expectancy
and compounded return are different questions, and higher timeframes win the
first while losing the second.

By era, to check it is not one period doing the work:

| interval | era | n | expectancy | t | costs |
|---|---|---:|---:|---:|---:|
| D | 2012–2016 | 228 | +0.194 | +1.93 | 21.4% |
| D | 2017–2021 | 239 | +0.274 | +2.81 | 13.0% |
| D | 2022–2026 | 314 | +0.123 | +1.40 | 30.3% |
| W | 1997–2009 | 30 | +0.294 | +1.06 | 4.1% |
| W | 2010–2018 | 98 | +0.068 | +0.48 | 23.4% |
| W | 2019–2026 | 105 | +0.397 | +2.68 | 5.0% |
| M | 2012–2026 | 29 | +0.971 | +3.85 | 1.0% |

Daily is positive in all three eras. Weekly is positive in all three but its
middle era is indistinguishable from zero. **Monthly is one era with 29
trades** — at ~1.5 trades a year it would take decades to establish, and the
+0.815 R headline should be read as a hint, not a result.

Two settings differ for the higher timeframes, both for structural reasons
rather than tuning:

- **Risk caps widen** (15% → 35% → 70%), because the LL candle's low sits
  further below entry the longer the bar. Measured p90 stop distance: daily
  10.5%, weekly 24.5%, monthly 59.6%.
- **S/R levels are off.** The level book is built from daily and weekly
  pivots, which sit at or *below* a weekly or monthly execution timeframe —
  it would be reading support off a faster chart than the one being traded.
  `htf_daily` and `weekly_daily` are refused on W and M for the same reason,
  with a message rather than silently.

**Multi-timeframe confluence is rare.** A snapshot of live setups gave 13 on
daily, 50 on weekly, 7 on monthly, and **zero overlap** between any pair.
With those counts chance alone predicts about one, so a single snapshot proves
little either way — but it does mean confluence cannot be the entry rule
without starving the sample.

### Filter × universe, daily, long, 2012-02-08 → 2026-11-20

Portfolio of 5 concurrent positions, delivery costs, 1:2 target:

| universe | filter | raw n | raw exp | raw t | n | exp R | t | PF | ann % | maxDD % | ret/DD | cost % |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| nifty200 | none | 5,418 | +0.108 | +5.10 | 892 | +0.093 | +1.57 | 1.11 | +4.3 | 43.3 | 0.10 | 40.2 |
| nifty200 | ema_stack | 2,897 | +0.152 | +5.09 | 830 | +0.095 | +1.55 | 1.11 | +4.2 | 40.4 | 0.11 | 40.6 |
| nifty200 | swing_structure | 1,112 | +0.168 | +3.61 | 639 | +0.147 | +2.37 | 1.24 | +6.7 | 26.5 | 0.26 | 23.7 |
| nifty200 | htf_daily | 2,951 | +0.143 | +4.85 | 812 | +0.121 | +1.94 | 1.16 | +5.8 | 31.7 | 0.18 | 32.3 |
| nifty200 | weekly_daily | 1,721 | +0.166 | +4.48 | 708 | +0.145 | +2.54 | 1.22 | +6.8 | 26.7 | 0.25 | 26.6 |
| **nifty500** | **swing_structure** | 2,346 | +0.166 | +5.09 | **777** | **+0.228** | **+4.11** | **1.35** | **+11.0** | **26.7** | **0.41** | **17.3** |
| nifty500 | none | 11,084 | +0.119 | +8.13 | 876 | +0.138 | +2.29 | 1.18 | +6.8 | 31.7 | 0.21 | 28.0 |
| nifty500 | htf_daily | 6,026 | +0.114 | +5.73 | 897 | +0.088 | +1.51 | 1.11 | +4.4 | 35.0 | 0.13 | 39.1 |
| nifty500 | ema_stack | 5,880 | +0.124 | +6.07 | 960 | +0.085 | +1.51 | 1.10 | +4.5 | 39.3 | 0.11 | 41.1 |
| nifty500 | weekly_daily | 3,590 | +0.130 | +5.15 | 824 | **+0.048** | **+0.93** | 1.08 | +2.8 | **54.9** | 0.05 | **48.7** |

**`swing_structure` on the Nifty 500 is the best cell on every column that
matters** — expectancy, significance, profit factor, return, drawdown and
cost share — and it is the only cell that clears t = 3.

**The cost column explains the whole table.** The wider universe adds 296
smaller names. `swing_structure` demands consecutive lower highs *and* lower
lows, a genuine structural downtrend, so it keeps selecting large clean moves
and its cost share **falls** from 23.7% to 17.3%. `weekly_daily` instead drags
in small names whose moves are too thin to carry the delivery toll: its cost
share nearly **doubles** to 48.7% and takes the edge with it, from t = +2.54
down to t = +0.93.

Note also that on the Nifty 500, `weekly_daily` (+0.048 R) is beaten by **no
filter at all** (+0.138 R). A screen that underperforms its own control group
is not a screen.

The strategy works on the **daily** chart and fails on 15m and 1H. The reason
is the same number in both cases — the size of the move relative to its cost.

```bash
python3 llr.py backtest --interval 1d --trend-filter swing_structure --preset daily
```

**Daily, Nifty 200, 2012-02-08 → 2026-11-19, SL below the LL low, target 1:2,
delivery costs:**

| Trend filter | Trades | Win% | Expectancy | Profit factor | Net |
|---|---:|---:|---:|---:|---:|
| none | 890 | 37.9% | +0.092 R | 1.11 | +6,32,563 |
| ema_stack | 828 | 37.9% | +0.095 R | 1.11 | +6,16,555 |
| swing_structure | 639 | 40.8% | **+0.147 R** | **1.24** | +9,82,864 |
| htf_daily | 810 | 38.8% | +0.121 R | 1.16 | +8,47,110 |

Positive under every filter, which matters more than the best cell. Detail for
`swing_structure`: 40.8% win rate against the 33.3% a 1:2 payoff needs, average
hold 19 days, max drawdown 26.95 R.

**Costs are 23.7% of gross here, against 94–194% intraday.** That single
contrast is the whole finding. Delivery charges are *dearer* in absolute terms
than intraday (~0.222% round trip vs ~0.082%, because delivery STT is 4× and
hits both legs) — but a 19-day move is large enough to absorb them, and a
15-minute move is not.

**Your liquidity sweep instinct holds up on daily.** Swept setups: 44.2% win,
+0.277 R, PF 1.46, against 40.4% / +0.129 R / 1.21 un-swept. The opposite of
what the 15m data said.

### It survives the tests that killed the intraday version

Four independent periods, every one positive:

| Period | Trades | Win% | Expectancy | PF |
|---|---:|---:|---:|---:|
| 2012–2015 | 147 | 36.1% | +0.023 R | 1.05 |
| 2016–2019 | 146 | 47.3% | +0.342 R | 1.66 |
| 2020–2022 | 123 | 45.5% | +0.235 R | 1.40 |
| 2023–2026 | 206 | 38.8% | +0.067 R | 1.10 |

Parameter response is smooth, not a spike — the signature of a real effect
rather than a fitted one:

| Target | PF | | Pivot strength | PF |
|---:|---:|---|---:|---:|
| 1.0 R | 0.97 | | 2 | 1.23 |
| 1.5 R | 1.14 | | 3 | 1.24 |
| **2.0 R** | **1.24** | | 4 | 1.20 |
| 2.5 R | 1.27 | | 5 | 1.06 |
| 3.0 R | 1.30 | | 7 | 1.29 |
| 4.0 R | 1.35 | | | |

Your 1:2 sits comfortably in positive territory. Wider targets score better
still, monotonically, up to at least 4R. **1:1 breaks it** — the floor sits
between 1.0 R and 1.5 R.

### Why 1:1 fails, in two numbers

Same setups, same stop, only the target changed (`swing_structure`, daily):

| | Target 1:1 | Target 1:2 |
|---|---:|---:|
| Trades | 851 | 639 |
| Win rate | 52.3% | 40.8% |
| Needs (before costs) | 50.0% | 33.3% |
| Avg hold | 10.0 days | 19.3 days |
| **Gross per trade** | **Rs 352** | **Rs 2,016** |
| **Cost per trade** | **Rs 481** | **Rs 478** |
| Net per trade | −Rs 129 | +Rs 1,538 |
| Profit factor | 0.97 | 1.24 |
| Max drawdown | **49.21 R** | 26.95 R |

**Cost per round trip is a fixed toll — Rs 478 either way.** Halving the target
does not halve the toll; it leaves it untouched while cutting gross by 5.7×.
At 1:1 the toll is larger than the take.

The win rate does rise to 52.3%, comfortably above the 50% a 1:1 payoff needs
on paper. That 2.3-point margin is exactly what costs consume, which is why
charges jump from 23.7% of gross at 1:2 to 136.7% at 1:1.

Shorter holds also recycle the 5-position portfolio limit faster, so a smaller
target buys *more* round trips at a worse price. And drawdown nearly doubles:
1:1 is worse on return **and** worse on risk.

This is the same arithmetic that sank the fixed-percent targets below, and it
is the one result that has reproduced on every timeframe tested.

### CORRECTION: the daily edge is real, and it is the pattern

The section below concluded that the daily result was mostly market drift. A
better-designed control says that was **wrong**, and this section supersedes it.

The flaw: the long/short decomposition treated the two books as mirror images,
but they are not. The long screen selects *falling* stocks and the short
screen selects *rising* ones, so the two sides trade different names with very
different baseline returns. The asymmetry I attributed to the pattern's
absence was really the universe's.

The right control keeps everything and removes only the pattern: same
universe, same weekly+daily screen, same stop reference (last confirmed swing
pivot), same 1:2 target, same costs — entering on a **random** bar instead.

Daily, weekly+daily downtrend screen, 8 seeds:

| | Pattern trades | Pattern | Random | Edge | Δt |
|---|---:|---:|---:|---:|---:|
| **long** | 1719 | **+0.165 R** | +0.003 R | **+0.162** | **+4.07** |
| short | 3689 | −0.268 R | −0.345 R | +0.077 | +2.92 |

**Random entry in this universe earns nothing (+0.003 R).** The pattern earns
+0.165. The difference is +0.162 R at t = +4.07 — the pattern is doing the
work, not the market.

It adds value on the short side too (+0.077, t = +2.92). The short book still
loses, but because shorting rising stocks in this market is a losing
proposition at −0.345 baseline, not because the signal is worthless.

The edge over random holds in every period:

| Window | Trades | Pattern | Random | Edge | PF |
|---|---:|---:|---:|---:|---:|
| 2012–2015 | 320 | +0.231 | −0.055 | +0.286 | 1.42 |
| 2016–2019 | 480 | +0.130 | +0.094 | +0.035 | 1.22 |
| 2020–2022 | 293 | +0.391 | +0.279 | +0.113 | 1.71 |
| 2023–2026 | 583 | +0.106 | −0.076 | +0.183 | 1.16 |

**This control also absorbs survivorship bias**, which was the largest
outstanding caveat. The random book is drawn from the same today's-Nifty-200
universe over the same 15 years, so the bias inflates both sides equally and
the *difference* is robust to it. What survives is the pattern.

### Support and resistance

Setups sitting on a level the market has already turned at do better:

| Bucket | Trades | Win% | Expectancy | t | PF |
|---|---:|---:|---:|---:|---:|
| **at S/R** | 904 | 42.6% | **+0.217** | +4.24 | **1.35** |
| no level | 815 | 39.8% | +0.108 | +2.00 | 1.18 |

Both are profitable; the S/R bucket is better by +0.109 R. The gap holds in
every period:

| Window | at S/R | no level | Gap |
|---|---:|---:|---:|
| 2012–2015 | +0.317 | +0.175 | +0.141 |
| 2016–2019 | +0.181 | +0.061 | +0.120 |
| 2020–2022 | +0.410 | +0.371 | +0.038 |
| 2023–2026 | +0.163 | +0.037 | +0.126 |

**Treat it as a preference, not a filter.** Two reasons for the hedge. The
difference is about 1.5 standard errors on the full sample — consistent in
sign everywhere, but not individually decisive. And it depends on how a level
is defined: the gap survives any tolerance at 2 touches (+0.048 to +0.110)
but fades at 3 touches (+0.021) and reverses at 4 (−0.013).

That last point is not noise-shaped, it has a market reading: a level tested
four or more times is one whose resting liquidity has already been eaten. The
strength buckets agree, peaking at 2–3 touches and falling after:

| Touches | Trades | Expectancy | Verdict |
|---|---:|---:|---|
| 0 | 385 | +0.058 | inconclusive |
| 1 | 430 | +0.152 | profitable |
| **2–3** | **520** | **+0.263** | **profitable** |
| 4–6 | 278 | +0.149 | inconclusive |
| 7+ | 106 | +0.172 | inconclusive |

Ranking contested portfolio slots by level strength does **not** help
(+0.103 against +0.145 chronological, within noise) — most likely because
ranking by *highest* strength preferentially picks the 4+ bucket that
underperforms. The option exists (`prefer_levels`) and is off.

**Levels are built point-in-time.** Each pivot carries the date it became
knowable, including the detector's confirmation lag, and `LevelBook.advance()`
admits them as the backtest walks forward. Scanning the whole series instead
would let a pivot from next March justify a trade in January, and would make
any S/R filter look brilliant. `test_a_level_cannot_support_a_trade_that_
predates_it` pins that down.

### The weekly + daily screen

Screening for a downtrend on the **weekly and daily charts together** — the
way the setup is actually hunted by hand — is what the earlier runs were
missing. They used a daily filter alone, which is materially looser.

| Filter | Trades | Win% | Expectancy | t | PF |
|---|---:|---:|---:|---:|---:|
| none | 5416 | 39.2% | +0.107 | +5.08 | 1.16 |
| htf_daily | 2949 | 40.4% | +0.143 | +4.83 | 1.22 |
| swing_structure | 1112 | 41.7% | +0.167 | +3.59 | 1.27 |
| **weekly_daily** | **1719** | **41.2%** | **+0.165** | **+4.45** | **1.26** |

It matches the best previous filter's expectancy on 55% more trades — the same
edge, better powered. `CompositeTrend` requires *every* constituent timeframe
to agree, because "down on W and D" means both.

### The superseded argument

What follows is the original drift decomposition, kept because the reasoning
is still worth seeing and because its failure mode is instructive: a control
that looks symmetric but is not will mislead you confidently.

Running the mirrored SHORT setup supplies the control that was missing, and it
is damning. Same engine, same bars, same costs, same 1:2 — only the direction
reflected:

| Trend filter | Long | Short | Half-sum (pattern) | Half-difference (drift) |
|---|---:|---:|---:|---:|
| none | +0.092 R | −0.271 R | **−0.090 R** | +0.181 R |
| ema_stack | +0.095 R | −0.226 R | **−0.066 R** | +0.161 R |
| swing_structure | +0.147 R | −0.285 R | **−0.069 R** | +0.216 R |
| htf_daily | +0.121 R | −0.213 R | **−0.046 R** | +0.167 R |

A direction-neutral pattern edge would show up in BOTH books. Split each pair
into a symmetric part (the half-sum, what the pattern contributes either way)
and an antisymmetric part (the half-difference, what being long contributes),
and the pattern lands at **−0.05 to −0.09 R** while direction supplies
**+0.16 to +0.22 R**. Consistent across all four filters.

On 15m, where there is no overnight drift to capture, the same decomposition
gives a drift term of −0.009 to −0.074 R — essentially zero, as it should be.
The daily asymmetry is not an artefact of the method.

Costs are only 20–31% of gross on the daily shorts, so this is not a cost
story: the gross itself is deeply negative, at a 26% win rate against the
33.3% a 1:2 needs.

**Read the daily table above as roughly "a 15-year bull market, entered via
this pattern" rather than "this pattern has an edge."** That does not make it
unprofitable — the long book did make money, net of honest costs, in four
independent periods — but the mechanism is mostly beta, and beta is available
more cheaply and with less drawdown than 639 timed trades.

### Other caveats

- **Survivorship bias, and it is not small.** The universe is *today's* Nifty
  200 back-tested to 2012. Companies that fell out of the index, or delisted,
  are absent — so this measures the setup on names that went on to succeed.
  Fixing it needs point-in-time constituent lists. It compounds the drift
  problem above rather than offsetting it.
- **The most recent period is the second weakest** (2023–2026, PF 1.10). That
  may be regime, or it may be decay.
- **Max drawdown 26.95 R** — at 1% risk per trade, roughly a 27% peak-to-trough
  equity decline. Real, and survivable only if sized for.
- **Daily shorts are not executable in cash equity anyway.** Indian cash
  shorts must be squared off intraday; carrying one overnight needs futures or
  options. The daily short column is a diagnostic, not a tradeable book.

---

## The short setup

The mirrored sell side — uptrend, higher high, close below the HH candle's
low, green candle back above it, close below again:

```bash
python3 llr.py backtest --interval 15m --preset intraday --direction short
```

**15m intraday, Nifty 200, 60 days:**

| Trend filter | Trades | Win% | Expectancy | PF |
|---|---:|---:|---:|---:|
| none | 397 | 44.6% | −0.110 R | 0.82 |
| ema_stack | 329 | 44.7% | −0.055 R | 0.91 |
| swing_structure | 187 | 43.3% | −0.088 R | 0.92 |
| htf_daily | 231 | 44.2% | −0.065 R | 0.95 |

Negative, like the long side, though less so and on a better win rate (43–45%
against 37–42%). The same cost arithmetic applies.

Long and short are one state machine parameterised by a `Direction` strategy,
not two implementations — so a rule fixed on one side cannot silently fail to
reach the other. `test_long_and_short_are_exact_mirrors` reflects a candle
sequence about a price axis and asserts the mirrored engine produces the
mirrored signal, which catches a flipped comparison anywhere in the direction
object, the state machine or the runner.

### Is intraday dead, or just my slippage assumption?

Slippage at 0.05%/leg is the softest number in this project, so it is worth
asking how much of the intraday verdict rests on it. On 15m it turns out to
rest on it entirely:

| Slippage/leg | 15m long PF | 15m short PF |
|---|---:|---:|
| 0.05% | 0.99 | 0.92 |
| 0.02% | 1.12 | 1.10 |
| 0.00% | 1.28 | 1.24 |

That looks like "it works if you execute well" — and it is not. Two checks
kill it.

**The 2-year hourly sample stays negative even at zero cost:**

| Slippage/leg | 60m long PF | 60m short PF |
|---|---:|---:|
| 0.05% | 0.78 | 0.72 |
| 0.02% | 0.83 | 0.76 |
| 0.00% | 0.86 | 0.78 |

1,170 trades across two years, frictionless, still 0.78–0.86. There is no
gross edge to recover.

**And the favourable 15m cell does not survive a split** (0.02% slippage):

| Window | Long PF | Short PF |
|---|---:|---:|
| 2026-08-24 → 2026-10-05 | 0.92 | **1.22** |
| 2026-10-06 → 2026-11-19 | **1.33** | 0.95 |

Long and short flip in *opposite* directions between halves. That is not an
edge appearing and disappearing — it is the strategy capturing whichever way
the market happened to move in a six-week window, the same drift effect the
daily decomposition isolated. The 15m window is 60 trading days, one regime,
and cannot distinguish the two.

**Conclusion: the setup has no intraday edge, at any slippage.** Better
execution does not rescue it, because there is nothing to rescue.

---

## A second setup: inside-bar breakout

A different pattern entirely, tested on the same machinery: a higher-timeframe
candle closes inside its predecessor's range, lower-timeframe candles stay
within that box, and the first close outside it is the trade — long above,
short below, stop at the opposite side, target 1:2.

```bash
python3 llr.py inside-bar --interval 15m --htf 60m --preset intraday
```

Nifty 200, both directions, intraday costs:

| Execution | Box | Trades | Win% | Expectancy | PF |
|---|---|---:|---:|---:|---:|
| 15m | 60m | 634 | 43.4% | −0.133 R | 0.86 |
| 5m | 60m | 635 | 40.2% | −0.214 R | 0.85 |
| 5m | 15m | 817 | 38.3% | −0.225 R | 0.72 |
| 60m | 1d | 2509 | 43.2% | −0.075 R | 0.74 |
| **15m** | **1d** | **214** | **47.7%** | **+0.002 R** | **1.10** |

One positive cell — the classic "daily inside bar, trade the 15-minute break".
It fails three independent checks:

- **Neither direction is profitable alone.** Long 0.94, short 1.04, both 1.10.
  A combined book beating each of its halves is the 5-position portfolio limit
  selecting a different subset, not an edge.
- **The split sample flips**: 1.15 in the first half, 0.92 in the second.
- **A more realistic entry kills it.** Modelling the breakout as a resting
  stop order filled at the level (`breakout_trigger: touch`) rather than
  waiting for a close takes it from 1.10 to **0.94**. Touch is how a breakout
  is actually traded, and it scored worse on every pairing.

Expectancy is +0.002 R before any of that — a rounding error, not a strategy.

### Single timeframe (15m box, 15m breakout) — the clearest result in the project

```bash
python3 llr.py inside-bar --interval 15m --htf 15m --preset intraday
```

48,031 inside bars, 17,255 trades. The largest sample here by an order of
magnitude, and the portfolio limit is reported alongside the raw book because
it compresses 17,255 trades to 732 and would otherwise dominate the answer:

| Direction | Book | Trades | Win% | Expectancy | PF |
|---|---|---:|---:|---:|---:|
| both | raw | 17,255 | 37.4% | −0.208 R | 0.76 |
| both | portfolio | 732 | 39.5% | −0.221 R | 0.78 |
| long | raw | 11,150 | 36.2% | −0.241 R | 0.74 |
| short | raw | 12,186 | 37.0% | −0.205 R | 0.74 |

Long and short are near-identical (−0.241 vs −0.205), so unlike the daily
reversal result this is **not** a drift artifact — it is symmetric failure.
Raw and portfolio books agree. Every cut gives the same answer.

**And here is the whole project in two numbers.** Strip slippage to zero —
perfect fills, no spread, no impact:

| Slippage/leg | Trades | Win% | Expectancy | PF | Gross |
|---|---:|---:|---:|---:|---:|
| 0.05% | 17,255 | 37.4% | −0.208 R | 0.76 | −75,41,764 |
| 0.02% | 17,529 | 39.6% | −0.111 R | 0.89 | +1,01,306 |
| 0.00% | 17,671 | 40.8% | −0.050 R | **0.99** | +47,54,390 |

Frictionless, the pattern **does** have an edge — Rs 269 per trade of gross
profit over 17,671 trades. The statutory charges are Rs 304 per trade.

```
  frictionless gross edge   Rs 269 / trade
  statutory charges alone   Rs 304 / trade
                            ----------------
  shortfall                 Rs  35 / trade
```

The pattern works. The tax bill is bigger than the edge. No amount of
execution skill closes that gap, because brokerage, STT, exchange fees, stamp
duty and GST are not execution — they are a fixed toll on every round trip,
and an intraday move in a Nifty 200 name is simply not big enough to pay it.

**Verdict: no intraday edge, same as the reversal setup.** Two structurally
different patterns, the same answer, for the same reason — the move inside one
intraday session does not clear the round-trip toll.

### Forex: the toll disappears, and it does not help

If a fixed statutory toll is the problem, forex is the obvious escape. Spot FX
has no STT, no stamp duty, no exchange charge, no SEBI fee and no GST — just
spread plus, on an ECN account, commission. Round trip is roughly a tenth of
Indian intraday equity.

```bash
python3 llr.py inside-bar --interval 60m --htf 60m --index forex_all --preset forex
```

17 pairs, 2 years of hourly data (294,000 bars), both directions:

| Execution | Box | Trades | Win% | Expectancy | PF | Costs/gross |
|---|---|---:|---:|---:|---:|---:|
| 15m | 15m | 1,318 | 22.8% | −0.497 R | 0.24 | 6.7% |
| 60m | 60m | 5,180 | 31.8% | −0.358 R | 0.51 | 7.1% |
| 15m | 60m | 1,047 | 22.0% | −0.465 R | 0.21 | 6.3% |
| 60m | 1d | 1,040 | 35.5% | −0.199 R | 0.49 | 6.3% |

Costs land at 6–7% of gross, exactly as hoped — and the result is far *worse*
than equity. Removing the time cap entirely (it was truncating winners: average
win rose from 1.06 R to 1.83 R) still leaves 2,301 trades at 28.9% wins against
the 33.3% a 1:2 needs, PF 0.65. Long 0.62, short 0.60 — symmetric, so not a
drift artifact.

**The two markets fail for opposite reasons, and that is the useful part:**

| | Indian equity 15m | Forex 60m |
|---|---|---|
| Costs as share of gross | 63% | **7%** |
| Gross edge | **positive** (+Rs 269/trade) | **negative** (−2.24 M over 2,301) |
| Verdict | pattern works, toll too big | toll trivial, pattern does not work |

Cheap execution cannot rescue a pattern with negative gross edge. Breakouts in
FX majors underperform a random 1:2 entry (28.9% vs ~33%), which is consistent
with the well-known tendency of intraday FX ranges to hold and false-break.

Two caveats on this negative, both untested and both plausibly material:

- **No session filter.** These runs trade all 24 hours, including the Asian
  dead zone where real spreads are several times the modelled figure and
  breakouts are least reliable. A London/NY-only filter is the obvious next
  test.
- **If breakouts reliably fail, fading them is the implication.** That is not
  a flag flip — a fade needs its own re-entry confirmation and a different
  stop reference (above the failed break, not the box edge), so it is a new
  setup rather than an inverted signal. Not built, not tested, not claimed.

Also note yfinance FX bars carry no volume and are indicative rather than
exchange-matched, so the modelled spread is uniform where a real one is not.

### Session filter, gold, and all three setups

The session filter was the most promising untested lever, so it got built
(`--session all | london | newyork | london_ny | overlap | asian`, windows in
UTC because that is how FX sessions are defined). All three setups, 60m,
two years:

| Setup | Universe | Session | Trades | Expectancy | t | Verdict |
|---|---|---|---:|---:|---:|---|
| LL reclaim (long) | forex | all | 620 | −0.261 | −4.72 | unprofitable |
| LL reclaim (long) | forex | london_ny | 401 | −0.232 | −3.34 | unprofitable |
| LL reclaim (long) | forex | overlap | 145 | −0.355 | −3.22 | unprofitable |
| HH breakdown (short) | forex | all | 727 | −0.359 | −7.20 | unprofitable |
| HH breakdown (short) | forex | london_ny | 450 | −0.286 | −4.40 | unprofitable |
| inside bar | forex | all | 7307 | −0.383 | **−24.28** | unprofitable |
| inside bar | forex | london_ny | 6084 | −0.395 | −23.00 | unprofitable |
| inside bar | gold | all | 518 | −0.136 | −2.11 | unprofitable |
| inside bar | gold | london_ny | 452 | −0.164 | −2.40 | unprofitable |
| inside bar | gold | overlap | 211 | −0.051 | −0.50 | inconclusive |
| inside bar | silver | all | 758 | −0.165 | −3.18 | unprofitable |

**The session filter does not rescue anything.** London/NY nudges forex LL
reclaim from PF 0.69 to 0.73 and leaves the inside bar at 0.58. No consistent
direction, and every adequately-powered cell stays decisively negative.

**Gold's exciting cells are all tiny.** LL reclaim on gold showed PF 3.08
(London/NY) and PF 9.34 (overlap) — on **10 trades and 3 trades**. Expectancy
+0.433 ± 0.503 SE and +0.945 ± 1.019 SE: both within one standard error of
zero. Silver, gold's closest analogue, gives the opposite sign on the same
setup. That is noise, and tightening the session filter manufactures more of
it by shrinking n.

### Every report now states its own statistical power

The gold cells are exactly the trap this project kept walking into, so the
report now carries the standard error of expectancy, a t-statistic, and a
one-word verdict:

```
  expectancy          +0.433 R per trade  (+/- 0.503 SE, t = +0.86)
  verdict             UNDERPOWERED (n=10)
```

`UNDERPOWERED` below 100 trades, `INCONCLUSIVE` at |t| < 2, otherwise
`PROFITABLE` / `UNPROFITABLE`. Applied to every headline result in this
README:

| Result | Trades | Expectancy | t | Verdict |
|---|---:|---:|---:|---|
| NSE daily, swing_structure, LONG | 1112 | +0.167 | +3.59 | **profitable** |
| NSE daily, htf_daily, LONG | 2949 | +0.143 | +4.83 | **profitable** |
| NSE daily, none, LONG | 5416 | +0.107 | +5.08 | **profitable** |
| NSE daily, swing_structure, SHORT | 1732 | −0.264 | −6.99 | unprofitable |
| NSE daily, htf_daily, SHORT | 4459 | −0.256 | −11.37 | unprofitable |
| NSE 15m inside bar | 17255 | −0.208 | −21.16 | unprofitable |

The daily long book is genuinely significant, not luck. The daily short book
is significantly *negative* by a wider margin — which is the drift
decomposition again, now with error bars on it.

The box's own lower-timeframe constituents are inside it by construction, so
the engine only activates a box once its higher-timeframe bar has closed.
Watching them would manufacture signals out of arithmetic; `test_an_hourly_box_
activates_only_after_its_own_bar_closes` pins that down.

---

## A third setup: the fakey / W-bottom

A lower low, a rally away from it, a **mandatory** liquidity sweep back
through it, then a close above the low-making candle on good volume.

```bash
python3 llr.py backtest --interval 60m --index forex_all --preset forex   # see --help
```

Distinct from the LL reclaim engine despite the shared reference candle: there
the sweep was an optional tag and the shape was reclaim → retest → reclaim.
Here the sweep is required and the shape is a W.

**Forex, 60m, two years** — adequately powered, and decisive:

| Direction | Pivot | Session | Trades | Expectancy | t | PF |
|---|---:|---|---:|---:|---:|---:|
| long | 1 | all | 1289 | −0.188 | −4.71 | 0.80 |
| short | 1 | all | 1277 | −0.341 | −8.92 | 0.64 |
| long | 1 | london_ny | 902 | −0.170 | −3.56 | 0.83 |
| long | 3 | london_ny | 612 | −0.261 | −4.60 | 0.76 |

Unprofitable — **but the best forex result in this project.** Compare the same
market and timeframe: inside bar PF 0.58–0.61, LL reclaim 0.69–0.73, fakey
0.76–0.83. Requiring the sweep genuinely improves things. It does not improve
them enough.

### Gold alone cannot be answered with this data

Every gold and silver cell came back `UNDERPOWERED` — n = 14 to 56. Gold at
60m over two years yields only ~30 setups, and the eye-catching ones
(PF 1.36–1.49 long) carry a standard error of 0.26–0.33 against an expectancy
of +0.26–0.31, i.e. t ≈ 0.9. That is not a weak edge, it is **no information**.
Detecting a +0.2 R edge at t = 2 needs roughly 200 trades; gold supplies 30.

So the honest answer on gold specifically is *we cannot tell*, and the fix is
more instruments of the same character rather than more parameters.

### Commodities basket (11 futures, including gold)

| Session | Direction | Pivot | Volume | Trades | Expectancy | t | Verdict |
|---|---|---:|---|---:|---:|---:|---|
| all | long | 1 | — | 556 | −0.024 | −0.39 | inconclusive |
| all | short | 1 | — | 520 | −0.080 | −1.26 | inconclusive |
| all | long | 1 | 1.5× | 405 | +0.003 | +0.04 | inconclusive |
| all | long | 3 | — | 338 | −0.035 | −0.45 | inconclusive |
| london_ny | long | 1 | — | 437 | −0.039 | −0.55 | inconclusive |
| london_ny | short | 1 | — | 407 | −0.086 | −1.20 | inconclusive |

Expectancy sits on zero (−0.09 to +0.003) with t between −1.3 and 0. With 556
trades the error bar is ±0.12 R, so a large edge is ruled out and a small one
is not. This is the closest anything outside the NSE daily long book has come
to break-even — notably better than forex, where the same setup is decisively
negative.

### Rule 4's volume filter does nothing measurable

- **It cannot run on spot forex at all.** Every yfinance FX bar reports zero
  volume, so the filter abstains rather than silently passing or blocking
  everything. The engine reports whether volume was available.
- **On futures, where volume is real, it has no detectable effect.**
  Commodities long: PF 1.26 → 1.06, expectancy −0.024 → +0.003, trades
  556 → 405. It removes a third of the trades and moves expectancy by less
  than a tenth of its own standard error.

The entry bar is excluded from the average it is judged against, so a heavy
breakout cannot inflate its own baseline — a detail that would otherwise make
the filter quietly self-fulfilling.

---

## A fourth setup: Marubozu retracement

A big candle with almost no wick, a 50–60% pullback into it bought with a
resting limit, stop below the candle's low.

**Forex majors (7 pairs), 60m, two years:**

| Session | Direction | Retrace | ATR× | Trades | Expectancy | t | PF |
|---|---|---:|---:|---:|---:|---:|---:|
| all | long | 0.5 | 1.5 | 749 | −0.349 | −6.91 | 0.63 |
| all | short | 0.5 | 1.5 | 815 | −0.329 | −6.71 | 0.61 |
| all | long | 0.6 | 1.5 | 694 | −0.373 | −7.14 | 0.60 |
| london_ny | long | 0.5 | 1.5 | 602 | −0.329 | −5.80 | 0.65 |
| london_ny | short | 0.5 | 1.5 | 648 | −0.283 | −5.05 | 0.67 |

Decisively unprofitable, symmetric across direction, and unmoved by the
session filter or by a stricter Marubozu definition (ATR 2.5× / body 0.9
only shrinks n). The deeper 60% entry is slightly *worse* than 50%.

**The geometry is the problem, and it is visible before any backtest.** The
stop sits below the candle's low while entry sits at its midpoint, so risk is
half the candle's range. A 1:2 target therefore needs price to travel a full
range from entry — half a Marubozu range *beyond the candle's own high*.

```
  marubozus found   1426
  limits filled      874  (61%)
  win rate         29.0%   (needs 33.3%)
  avg win / loss   +1.80 / -1.22 R
  costs / gross      8.3%
  exits            target 205, stop 511, gap_stop 20
```

Costs are 8% of gross, so this is not a friction story either — the pattern
simply does not extend that far often enough. Shrinking the stop (entering
deeper, or stopping at the 60% level rather than the low) would change the
arithmetic, but that is a different setup from the one specified.

### The entry is a limit, and that needed new machinery

Every other setup here fires on a close and fills at the next bar's open.
This one rests an order at a price. `Signal.limit_price` makes that explicit
and the runner fills it **on the signal bar**, because the order was placed
before that bar opened and executed as price traded through it — no future
information, but also not a next-open market fill, which would have measured
a different strategy entirely.

Two details that follow from modelling it honestly:

- A gap through the limit fills **better**, not worse. A buy limit at 105 on
  a bar opening at 102 fills at 102, and ignoring that would understate the
  setup.
- The bar that fills the order can also resolve it. Price fell to the limit
  and kept going; 511 of 749 trades ended at the stop, some on the entry bar
  itself.

---

## Can OHLCV find institutional accumulation? No — and absorption is backwards

Institutions slice parent orders with VWAP/TWAP/POV algorithms precisely so
they do NOT print a volume spike. So the classic footprint to hunt is not a
spike but **absorption**: sustained heavy volume that produces little price
movement, because a buyer is soaking up everything offered.

This was tested properly, with the control that the volume-breakout work
initially lacked — **the unconditional forward return of every bar**. Without
it, any signal in a rising market looks predictive.

**60m, 150 Nifty 500 symbols, 667,568 bars. Forward return in basis points /
t-statistic, measured from the next bar's open, no stop or target:**

| signal | n | +3 bars | +5 bars | +10 bars |
|---|---:|---:|---:|---:|
| **every bar (baseline)** | 667,568 | +0.4 / +2.0 | **+2.2 / +9.3** | **+6.8 / +20.2** |
| absorption: rvol>1.5, range<0.8× | 12,348 | +1.6 / +0.9 | +2.7 / +1.4 | +7.6 / +2.8 |
| ...and closes in upper 60% | 2,694 | +6.1 / +1.8 | +3.8 / +1.0 | +3.3 / +0.6 |
| **vol/range ≥ 3× normal** (extreme absorption) | 21,247 | **−1.7** | **−1.1** | **−1.6** |
| range EXPANSION: rvol>1.5, range>1.5× | 42,564 | +4.0 / +4.4 | **+7.8 / +6.5** | +9.9 / +6.1 |

Three conclusions, and the second was not expected:

**1. Absorption is indistinguishable from baseline.** 12,348 absorption events
return +2.7 bp at 5 bars; every bar in the dataset returns +2.2 bp. The signal
adds nothing. Whatever drift exists is the market, not the footprint.

**2. The strongest absorption signal is NEGATIVE.** Bars trading three times
the normal volume per unit of range — the purest "heavy volume, no movement"
condition — return **−1.1 to −1.7 bp**, *below* a baseline of +2.2. The folk
belief that volume without movement means a big buyer absorbing supply does
not survive contact with this data. Volume that goes nowhere is more often
two-sided fighting or distribution into demand than quiet accumulation.

**3. The opposite works better.** Range *expansion* on heavy volume returns
+7.8 bp at 5 bars (t = +6.5) against the +2.2 baseline. Volume that actually
moves price carries more information than volume that does not.

Even so: the best cell is ~5.6 bp of edge over baseline, against an NSE
intraday round trip near 82 bp. The same wall as everywhere else in this
README.

### What the volume term contributes: nothing

Isolating the two halves of the signal settles where the information lives:

| signal | n | +5 bars |
|---|---:|---:|
| close in upper 60%, drift < 2% — **no volume filter** | 73,350 | **+7.0 / +11.1** |
| the same, plus rvol > 1.5 | 3,224 | +6.6 / +2.1 |

Adding the volume condition cuts the sample 23-fold and **does not improve the
return**. The predictive content is entirely in where the bar closed — ordinary
short-term momentum — and none of it is in the volume. Whatever these filters
are selecting, it is not an institutional footprint.

**OHLCV cannot identify who is trading.** That is not a tuning problem, it is
a data problem: bars carry no counterparty identity, and volume does not
decompose into buying and selling without tick or quote data. The honest route
to institutional activity is data that *states* it — bulk and block deals,
insider disclosures, and NSE's daily delivery percentage — not an inference
from candles.

---

## A sixth setup: volume breakout on 1h — a real signal, too small to trade

A green candle whose volume exceeds every one of the last 20 bars; long at the
next bar's open, stop at the signal candle's low, target 1:2.

```bash
python3 llr.py volume-breakout --interval 60m --preset intraday
```

**Nifty 500, 60m, 475 symbols, 2,248,859 bars, Dec 2023 → Nov 2026:**

| preset | side | n | win% | expectancy | t | avg win | costs |
|---|---|---:|---:|---:|---:|---:|---:|
| intraday | long | 6,147 | 38.1 | −0.191 | −11.20 | +1.06 R | 36.6% |
| intraday | short | 5,628 | 42.8 | −0.145 | −8.87 | +0.94 R | 55.0% |
| swing | long | 2,838 | 35.3 | −0.323 | −9.23 | +1.65 R | **202.8%** |
| swing | short | 2,772 | 36.5 | −0.382 | −10.71 | +1.59 R | **205.3%** |

Unprofitable at t = −9 to −11, on samples large enough that there is nothing
to argue about. The parameter surface is uniformly negative too:

| mode | lookback | target | n | exp R | t | cost% |
|---|---:|---:|---:|---:|---:|---:|
| max | 20 | 2.0 | 6,147 | −0.191 | −11.20 | 36.6 |
| max | 20 | 1.0 | 7,367 | −0.193 | −13.53 | 36.2 |
| **max** | **140** | **2.0** | 2,893 | **−0.109** | −4.60 | 90.9 |
| max | 140 | 1.0 | 2,981 | −0.118 | −5.52 | 76.7 |
| mean | 20 | 2.0 | 6,484 | −0.253 | −15.32 | 26.4 |
| mean | 140 | 2.0 | 6,376 | −0.225 | −13.53 | 30.1 |

### Restricting to the first hour, and comparing against whole DAYS

A natural refinement: only candles opening **before 11:00**, and measure volume
against whole trading days rather than recent candles. Both targets, both
timeframes, both directions.

First, what "more than the volume of the last N days" can mean. The readings
are not close to each other:

| reference | 60m green candles before 11:00 |
|---|---:|
| `day_sum` — beats the N daily totals **added together** | 0.033% |
| `day_max` — beats the **busiest single day** of the last N | 0.421% |
| `day_mean` — beats the **average day** of the last N | 1.968% |
| `bar_max` — beats the busiest of the last 20 candles | 6.8% |

**1h, 20-day lookback, Nifty 500, 3 years:**

| reference | target | side | n | win% | exp R | t | verdict |
|---|---:|---|---:|---:|---:|---:|---|
| day_sum20 | 2.0 | long | 13 | 38.5 | −0.282 | −0.66 | UNDERPOWERED |
| day_sum20 | 2.0 | short | 20 | 60.0 | −0.194 | −0.48 | UNDERPOWERED |
| day_max20 | 2.0 | long | 352 | 38.6 | −0.122 | −1.70 | INCONCLUSIVE |
| **day_max20** | **2.0** | **short** | 211 | 53.6 | **+0.046** | +0.48 | INCONCLUSIVE |
| day_mean20 | 2.0 | long | 2,100 | 39.8 | −0.067 | −2.31 | UNPROFITABLE |
| bar_max | 2.0 | long | 3,778 | 38.2 | −0.170 | −7.76 | UNPROFITABLE |

**15m, 10-day lookback — only ~60 days of data exist, so read with care:**

| reference | target | side | n | exp R | t | verdict |
|---|---:|---|---:|---:|---:|---|
| day_sum10 | 2.0 | long | 6 | −0.253 | −0.20 | UNDERPOWERED |
| day_sum10 | 2.0 | short | **3** | −0.069 | −0.07 | UNDERPOWERED |
| day_max10 | 2.0 | short | 30 | +0.273 | +0.95 | UNDERPOWERED |
| bar_max | 1.0 | long | 574 | −0.194 | −4.19 | UNPROFITABLE |

**The literal reading cannot be tested.** `day_sum` yields 13–20 trades at 1h
and **three to six** at 15m. That is not a weak result, it is no result.

**Every cell with enough power to read is negative.** The only cells above
t = 2 in absolute terms are all unprofitable.

**The positive cells do not survive a split.** The best of the 32 is 1h /
day_max20 / short / 2R at +0.046 R. Cut in half:

| window | n | win% | exp R | t |
|---|---:|---:|---:|---:|
| to 2025-06-30 | 88 | 46.6 | **−0.104** | −0.83 |
| from 2025-07-01 | 114 | 58.8 | **+0.150** | +1.06 |

It changes sign. The full-sample figure is one negative half averaged with one
positive half — the same shape as the gold ATR cell elsewhere in this README,
and the reason the sweep prints a warning about being the best of many.

**But the ordering across references is consistent and worth keeping.**
Expectancy improves monotonically as the volume condition gets rarer —
bar_max −0.170, day_mean −0.067, day_max +0.046 — and short beats long in
every reference. That is the same direction as the forward-return measurement
below: rarer volume events carry more signal. The ordering is real even though
no single cell clears significance.

> **Reading the cost column**: it is costs over |gross|, so when gross is near
> zero the ratio explodes (one cell reads 682%). In those cells it means
> "gross was approximately nothing", not that costs were extraordinary.

### A geometry problem specific to this setup

In the best cell, **456 of 695 signals (66%) were refused as `risk_too_wide`.**

That is not a tuning accident, it is intrinsic. A candle that out-trades the
busiest of the last 20 days is almost always a wide-range candle, so a stop at
that candle's own low is a wide stop by construction — and the more
exceptional the volume, the wider it gets. The volume filter and the stop rule
are therefore pulling against each other: making the signal stronger makes the
trade less takeable under any fixed risk cap.

An ATR stop, or a stop at a fraction of the candle's range, would decouple
them. That is a different strategy from the one specified, and worth stating
as such rather than quietly substituting.

### Why it fails, and why that is not the same as "the idea is wrong"

**The win rate is not the problem.** 38.1% long clears the 33.3% a 1:2 payoff
needs. What fails is the payoff: the average win is **+1.06 R against a 2.00 R
target**, because a 1h NSE session is only 7 bars and the 14:30 entry cutoff
leaves an average hold of 2.5 bars. Half of all trades (3,080 of 6,147) are
closed by the bell rather than by the stop or the target — 639 reach the
target, 3,080 run out of day.

Holding overnight fixes the truncation and loses anyway: the average win rises
to +1.65 R, and **delivery costs then come to 203% of gross**. Intraday cuts
the winners off; swing lets them run and hands the proceeds to the exchange.

### The signal is real. It is about one-seventh of the toll.

Measuring the raw forward move after each signal — no stop, no target, so no
exit design to blame — over 20,947 signals:

| bars held | mean | median | t | win% |
|---:|---:|---:|---:|---:|
| 1 | −0.15 bp | −2.86 | −0.24 | 45.4 |
| 3 | +3.02 bp | −6.71 | +2.44 | 47.2 |
| 5 | +8.98 bp | −5.07 | +5.83 | 48.3 |
| **7** | **+12.28 bp** | −3.58 | **+6.77** | 49.0 |
| 14 | +10.33 bp | −7.09 | +4.15 | 48.8 |

**There is genuine information here.** The drift is positive and strongly
significant, it builds over about seven bars, and it strengthens as the volume
filter gets stricter — `max` beats `mean` in every row of the sweep, and a
140-bar lookback beats a 20-bar one. All three facts point the same way: rarer
volume events carry more signal.

It peaks at **12 basis points**, against an NSE intraday round trip of roughly
82 bp plus slippage.

The negative median beside a positive mean explains the backtest exactly. The
payoff is right-skewed: mostly small adverse moves, occasionally a large
favourable one. A stop at the candle's low with a bell at 15:15 is a machine
for keeping the small losses and cutting off the rare large winners that carry
the entire mean.

**This is the mirror image of the forex result elsewhere in this README.**
There the toll was trivial and the pattern was empty. Here the pattern has
content and the toll eats it. The two failure modes are worth telling apart,
because only one of them can be fixed by changing market.

---

## Three expanding marubozu on 3m gold: the pattern does not occur

Asked to test, on gold at 3 minutes: **three same-colour near-marubozu candles
whose bodies run 1× / 2× / 3×**, long on the third candle's close, stop at the
first candle's close.

It was not refuted on profitability. **It has no instances to measure.**

Two data facts first, both binding:

- **3m is not a yfinance interval.** It must be resampled from 1m, which is
  capped at **30 calendar days** — 9,154 3m bars, and that is the ceiling.
- **Spot `XAUUSD` does not exist on Yahoo.** `GC=F` (COMEX futures) is the only
  gold with intraday bars. `GOLD` is Barrick, the miner.

### Occurrences, every timeframe gold has

| timeframe | bars | median body/range | marubozu ≥0.85 | 3 in a row | **pattern** |
|---|---:|---:|---:|---:|---:|
| 3m (28 days) | 9,154 | 0.471 | 8.8% | 10 | **0** |
| 15m | 4,534 | 0.462 | 7.1% | 1 | **0** |
| 60m | 13,771 | 0.401 | 5.3% | 5 | **0** |
| 1d | 3,019 | 0.475 | 11.7% | 20 | 2 |

Zero at every intraday timeframe. Relaxing 1×/2×/3× from targets to *minimums*
(≥1.5×, ≥2.5×) does not rescue it, and nor does dropping the marubozu floor to
0.70 — that buys exactly one instance in 9,154 bars.

**Why, structurally:** gold's candles are wicky. Median body/range is 0.40–0.47,
so a ≥0.85 marubozu is only 5–9% of bars, three consecutive is ~0.1%, and
requiring same colour *and* monotonic body expansion on top drives it to zero.
The three conditions are near-independent, so their probabilities multiply.

### The two daily "instances" are data artifacts, not trades

The detector is correct — it finds textbook examples on the daily chart
(bodies 1.00× / 1.97× / 4.03×, body/range 0.95–1.00, all green). But:

```
  2017-12-27   volume        456   ( 0.4% of median)
  2017-12-28   volume        245   ( 0.2%)
  2017-12-29   volume         65   ( 0.1%)
  2019-09-20   volume          2   ( 0.0%)
  2019-09-23   volume          5   ( 0.0%)
  2019-09-24   volume         25   ( 0.0%)
                     median GC=F daily volume: 121,934
```

Two contracts. These are stale quotes from a near-dead contract month, and a
"perfect marubozu" on almost no ticks reflects an absence of trading, not
conviction.

### A trap for any future marubozu work on commodities

Worth recording separately, because it will silently corrupt anything that
keys on candle shape:

| series | bars | **zero-wick bars** (body/range ≥ 0.999) | zero-volume bars |
|---|---:|---:|---:|
| GC=F 1d | 3,019 | 126 (4.2%) | 36 |
| **SI=F 1d** | 3,018 | **496 (16.4%)** | 194 |
| GC=F 60m | 13,771 | 4 (0.03%) | 492 |

Silver's daily series is one-sixth synthetic-looking candles. That is why a
naive scan reports silver as having 113 three-marubozu sequences against gold's
20 — it is measuring data quality, not market behaviour. **Any marubozu filter
on these series needs a volume floor**, or it will select precisely the bars
where nothing traded.

### The two-candle version: it occurs, and it loses

Dropping to **two** expanding marubozu makes the pattern measurable, and the
geometry is far better: the stop at candle 1's close sits ~1 body-unit from
entry rather than the three-candle version's ~5.

```bash
python3 llr.py expansion --interval 3m --symbol 'GC=F' --sweep
```

**GC=F, 3m, 9,154 bars (26 days), both directions, forex cost profile:**

| marubozu ≥ | expansion ≥ | side | trades | win% | expectancy | t | PF |
|---:|---:|---|---:|---:|---:|---:|---:|
| 0.85 | 2.0× | long | 6 | 16.7 | −0.476 | −1.22 | 0.04 |
| 0.85 | 1.0× | long | 16 | 18.8 | −0.625 | −3.26 | 0.17 |
| 0.80 | 1.5× | short | 5 | 40.0 | +0.016 | +0.03 | 0.25 |
| 0.75 | 1.0× | long | 36 | 27.8 | −0.366 | −2.13 | 1.52 |
| 0.75 | 1.0× | short | 38 | 36.8 | −0.306 | −1.84 | 0.37 |
| 0.70 | 1.0× | long | 58 | 24.1 | **−0.433** | **−3.28** | 0.83 |
| 0.70 | 1.0× | short | 63 | 33.3 | **−0.389** | **−2.92** | 0.31 |

**Twenty-four of twenty-four cells are negative.** The single positive
(+0.016 at t = +0.03, n = 5) is noise. The two largest samples are
significantly negative at t = −3.28 and −2.92.

**Costs are not the story.** They run 3–5% of gross at the larger cells, an
order of magnitude below the Indian intraday figures elsewhere in this README.
This is the same shape as the forex inside-bar result: *toll trivial, pattern
does not work*.

It is also robust to the two obvious objections about the exit:

| | target 2R | target 1R |
|---|---:|---:|
| 24-bar hold cap | −0.433 (t −3.28) | −0.415 (t −3.46) |
| no hold cap | −0.590 (t −3.58) | −0.410 (t −3.05) |

Removing the cap makes it *worse*, so winners were not being truncated.

### Nor does fading it work

A pattern that loses this consistently invites the inverse. Measuring the raw
forward move after each signal — no stop, no target, so no exit design to argue
about — signed toward the direction the pattern points:

```
  setup                  n     +1b     +5b    +10b    +20b    +40b
  2 green, mbr 0.85     17    -4.0    -6.5    -8.2   -18.1   -22.6   (t -2.4)
  2 green, mbr 0.75     42    -0.9    -3.1    -4.2    -5.9    -1.3
  2 red,   mbr 0.75     43    -3.8    -4.5    -5.0    +4.2   +13.8
  2 green, mbr 0.70     70    -0.3    -3.0    -2.7    -3.9    -2.1
                                       basis points, mean per signal
```

Mostly adverse, which says the pattern marks short-term *exhaustion* rather
than ignition — the acceleration that triggers it is the end of the move, not
the start. But the effect is **2 to 22 basis points**, against a round trip of
roughly 11 bp on this cost profile, and the sign flips at longer horizons on
the red setups. There is a little information here and not enough to pay for
the spread.

### If this pattern is to be pursued

The two-candle reduction was tried and is covered above. What remains:

1. **Pick a less wicky instrument.** Gold's 3m candles have a median body/range
   of 0.47. Index futures and large-cap equities print cleaner candles, so the
   same rule would fire far more often. The scarcity is a property of the
   instrument's microstructure, not of the rule.
2. **More instruments, not more parameters** — the lesson from the gold-alone
   result elsewhere in this README. Pooling the commodities basket and FX
   majors would take n from ~60 to several hundred.
3. **Replace "marubozu" with a volume-confirmed range expansion** — same intent
   (one side won the whole bar) without selecting empty bars.

None of these change the direction of the finding, and the forward-return
measurement above is the reason to be pessimistic: the information content is
single-digit basis points before costs.

A geometric warning applies to all three, and it is visible before any
backtest. With bodies at 1:2:3 the move from candle 1's close to candle 3's
close is ~5 body-units, and that *is* the stop distance. A 2R target then needs
a further ~10 units — roughly 1.7× the entire three-candle move, again, after
the move has already happened. That is the same arithmetic that sank the
[Marubozu retracement](#a-fourth-setup-marubozu-retracement).

---

## Can this make 1% a day? No. Here is what it can do.

Asked for a strategy returning **1% per day minimum** with good capital
protection. The arithmetic settles the first half before any backtest:

```
  1% daily, compounded over 250 sessions   = 1.01^250 = 11.9x = +1,097% / yr
  Renaissance Medallion, 30 yrs, the best
  track record that exists                 = ~66% / yr gross
```

"Minimum" is the harder word. This strategy's daily standard deviation is 1.27%
and **53% of its active days are negative**; a floor of +1% every day is a
demand for something half a standard deviation above the mean, without
exception, forever.

What a day actually looks like here, from the report itself:

```
  days with an exit   667  of ~3648 sessions
  days >= +1%         146  (21.9% of active days)
```

146 days in 14.6 years cleared +1% — **4% of all trading sessions**. Not a
target to tune toward; a thing that happens occasionally.

### What was achievable instead

The brief then became *maximum risk-adjusted return under a 15% drawdown
ceiling*. Three measurements redirected the work:

**1. Nifty 500 scales the edge for free.** Raw expectancy is unchanged, the
sample doubles, significance rises sharply.

| Universe | Raw signals | Raw expectancy | t | Net (14.6 yrs) |
|---|---:|---:|---:|---:|
| nifty200 | 1,112 | +0.168 R | +3.61 | +98% |
| nifty500 | 2,346 | +0.166 R | **+5.09** | **+161%** |

**2. Harvesting more of it is not free — and this is the important one.** Of
2,346 raw signals, 5 slots take 777. Taking more makes the strategy *worse*:

| slots | annual | max DD | return/DD |
|---:|---:|---:|---:|
| 5 | +11.0% | 27.5% | **0.40** |
| 10 | +11.6% | 44.5% | 0.26 |
| 20 | +17.9% | 92.3% | 0.19 |
| unlimited | +23.9% | 121.6% | 0.20 |

Twenty concurrent long NSE equities is one leveraged bet on India, not twenty
bets. **Concurrent position count is the dominant drawdown driver**, and no
per-trade statistic can see it.

**3. So the target is the ratio, not the dial.** Return scales with position
size; so does drawdown; `return/DD` does not move. At 0.40, a 15% ceiling
permits only ~6%/yr. The ratio itself had to improve.

### The risk layer, and the three controls that failed

`llr.py portfolio --ablate`. Each row is base + **one** control, so nothing
rides along behind an earlier row:

| configuration | trades | annual | max DD | return/DD |
|---|---:|---:|---:|---:|
| base (slots only) | 777 | +11.0% | 26.7% | 0.41 |
| + index regime gate | 569 | +6.3% | 26.4% | 0.24 |
| + sector cap ≤2 | 776 | +8.5% | **37.9%** | 0.22 |
| + loss limit 4R/20d | 733 | +10.6% | 29.3% | 0.36 |
| **+ drawdown-scaled risk** | 777 | +8.5% | **15.3%** | **0.56** |
| ALL controls | 533 | +3.8% | 16.1% | 0.23 |

**Three of the four most-recommended risk controls in retail trading made this
strategy worse.** Specifically:

- **The 200-DMA index regime gate halves return and saves no drawdown.** The
  gate was verified working first — 74% of sessions above the 200 DMA, ~0% in
  2014/2017/2021/2024, 37% in 2020 — so this is not a bug. The reason is
  structural: this strategy *buys downtrending stocks reclaiming their lows*,
  so an index filter blocks precisely the post-crash windows when beaten-down
  names bounce hardest. A regime gate suits trend-following, not this.
- **The sector cap made drawdown worse** (26.7% → 37.9%). Rejecting a financial
  frees the slot for a substitute, and the substitutes were worse than the
  concentration.
- **All four together** (0.23) is far worse than any one alone. They compete for
  the same slots.

### Drawdown-scaled sizing: a reliable cap, not a reliable edge

Half size while equity sits >5% below its peak. It is the one control that
earned inclusion, and the distinction matters:

| period | base max DD | dd-scaled max DD | Δ return/DD |
|---|---:|---:|---:|
| 2012–2015 | 26.7% | **15.3%** | +0.03 |
| 2016–2019 | 20.7% | **13.5%** | +0.24 |
| 2020–2022 | 12.2% | **9.8%** | −0.11 |
| 2023–2026 | 23.0% | **15.0%** | −0.04 |

The **drawdown cap holds in every period**. The ratio gain does not — positive
in two, negative in two — so it is reported as a cap, not an edge. Roughly 2.5
points of annual return is its price.

Why it works at all: halving every position cannot change `return/DD`, since
both halve. Halving only *inside* a drawdown can, because losses cluster, so the
reduction lands disproportionately on bad runs.

**`dd_risk_factor: 0.0` — stopping entirely while underwater — is a trap:**
−0.5%/yr and 5,107 days underwater. The system stops trading and therefore never
makes the gains that would end the drawdown.

### The honest bottom line

```bash
python3 llr.py portfolio --index nifty500 --monthly
```

| | annual | max DD | return/DD | Sharpe |
|---|---:|---:|---:|---:|
| Strategy, dd-scaled | **+8.5%** | **15.3%** | **0.56** | 0.42 |
| Strategy, base | +11.0% | 26.7% | 0.41 | 0.40 |
| **Nifty 500 buy & hold** | **+12.7%** | 38.3% | 0.33 | — |

**A Nifty 500 index fund beat it on return** (+12.7%/yr against +8.5%) while
needing no trades, no screening and no discipline. The strategy's claim is
narrower and should be stated as exactly what it is: it gives up ~4 points of
annual return to **less than half the drawdown**, and it is better per unit of
risk taken (0.56 vs 0.33).

Whether that trade is worth making is a judgement about the investor, not about
the backtest. Three things to weigh honestly before it is:

- **It has 5 losing years in 15**, and the good years carry everything: 2017
  +36.9%, 2020 +26.1%, 2021 +20.7% against 2012 −5.6%, 2013 −3.6%, 2018 −3.4%,
  2025 −3.9%.
- **It is currently 787 days below its equity peak**, and the longest underwater
  stretch in the sample is 908 days. Two and a half years of no progress is the
  normal experience of this strategy, not an anomaly in it.
- **The last three years are +1.7%, −3.9%, +2.9%.** Whatever worked in 2017 and
  2020–21 is not working now.

Returns are on fixed starting capital: the runner sizes every trade off a
constant `sizing.capital_inr`, so compounding the reporting while sizing stays
flat would describe a strategy nobody ran.

---

## A fifth setup: RSI pullback in a daily MA stack

The daily 50/100/200 simple moving averages say a stock is trending; price
pulls back intraday to within 1% of the 50 DMA; RSI(14) dips below 40 and then
closes back above it. Long on the next 15m open, stop under the pullback's low,
2R target, flat by the bell. Short is the mirror.

Run on the **Nifty 500** — the universe this setup was specified against, and
the reason `config/universe.yaml` now carries a 496-name `nifty500` list.

**Nifty 500, 15m, 2026-08-24 .. 2026-11-20 (61 sessions, 733k bars):**

| Config | Trades | Win | Expectancy | t | PF |
|---|---:|---:|---:|---:|---:|
| long, swing-low stop | 387 | 34.1% | −0.301 | −4.97 | 0.64 |
| long, ATR stop | 428 | 36.0% | −0.282 | −4.41 | 0.79 |
| **long, MA gate OFF (control)** | 466 | 35.4% | **−0.254** | −4.46 | 0.72 |
| short, swing-low stop | 278 | 43.2% | −0.150 | −2.46 | 0.91 |
| short, ATR stop | 303 | 42.9% | −0.078 | −1.20 | 0.88 |
| *random entry, long* | 625 | 34.1% | *−0.312* | | 0.70 |
| *random entry, short* | 586 | 39.2% | *−0.241* | | 0.75 |

Unprofitable everywhere, and the two rows that matter are the ones that were
not the strategy.

**On the long side it has no edge at all.** −0.301 R against random entry's
−0.312 R on the same universe, timeframe, stop and target. The pattern is
selecting trades no better than a coin flip chooses them.

**The MA stack gate is worse than no gate.** Turning `require_ma_stack` off —
same universe, same warmup, same RSI rules — *improves* the long side from
−0.301 to −0.254. The 50/100/200 ordering is not a filter here, it is a cost.
That is the clearest finding in the run, and it was only visible because the
control group was built as a config flag rather than left as an exercise.

### The target multiple is not the problem

Nominal reward:risk barely moves the answer, in either direction:

| target_r | 0.75 | 1.0 | 1.5 | 2.0 |
|---|---:|---:|---:|---:|
| long | −0.298 | −0.292 | −0.304 | −0.301 |
| short | −0.168 | −0.161 | −0.145 | −0.150 |

### Why it loses, in three numbers

```
  costs / gross        28.2%
  exits                squareoff 161, stop 150, target 47, gap_stop 26
  avg win / avg loss   +1.09 R / -1.02 R   (against a 2.00 R target)
```

**42% of trades never resolve.** They are closed at 15:15 by the bell, not by
the stop or the target. The nominal 2R target is therefore fiction: realised
reward:risk is ~1.07, so the setup needs ~48% wins rather than the 33% a 2R
trade implies. It got 34.1%.

The squareoff trades are the only positive bucket (+0.115 R). Everything is
lost in the 150 stops at −1.15 R and, disproportionately, in 26 `gap_stop`
exits averaging **−2.09 R** — a 15m bar that opens through the stop fills at
the open, so a single sharp move costs double the budgeted risk. Costs then
take 28% of gross, which no 34% win rate can carry.

### Caveats, stated rather than buried

- **The sample is 61 sessions in one regime.** yfinance caps 15m history at 60
  calendar days, so this is all the intraday data that exists until the cache
  accumulates. A −0.30 R long result at t = −4.97 is solid *for this window*;
  it is not a statement about 2024.
- **About 15 configurations were tried**, so the best-looking cell needed
  checking rather than reporting. Splitting the window in half settles it:

  | Config | H1 (Aug 24–Oct 7) | H2 (Oct 8–Nov 20) |
  |---|---:|---:|
  | long, swing-low | −0.265 (t −3.13) | −0.274 (t −3.06) |
  | short, ATR stop | **+0.124** (t +1.29) | **−0.285** (t −3.37) |

  The long result is stable: the same loss in both halves, which is what a real
  (negative) effect looks like. The short/ATR cell **changes sign** — the
  whole-sample −0.078 was one lucky half averaged with one unlucky one. It was
  the most promising number in the run and it does not survive the split, which
  is the whole reason for taking it.
- `pullbacks found` (27,718) counts re-arming: price oscillating around the
  50 DMA band re-arms the setup repeatedly within a session. It is a diagnostic
  of how often the price condition was met, not a count of distinct pullbacks.

### What the machinery contributed

The MA stack is also registered as a plain trend filter, so the original
lower-low reclaim can be re-run against it with `--trend-filter ma_stack` and
ranked beside `ema_stack`, `htf_daily` and `none`. The daily MA map goes
through the same `_shift_one_session` guard as the daily trend verdict, so
there is now one implementation of the one-session lag rather than two.

---

## Testing the sweep hypothesis — and refuting it

Across four unrelated setups the same ordering kept appearing on forex 60m,
and it suggested the liquidity sweep was the active ingredient:

| Setup | Sweep required? | PF (long) |
|---|---|---:|
| fakey / W-bottom | yes | 0.76–0.83 |
| LL reclaim | optional tag | 0.69–0.73 |
| Marubozu retracement | no | 0.60–0.67 |
| inside-bar breakout | no | 0.58–0.61 |

The obvious test is to strip everything else away: one confirmed pivot is a
pool of stops, a bar wicks through it and closes back inside, enter. No W, no
reclaim, no retest. 60m, two years, long side:

| Universe | Setup | Trades | Expectancy | t | PF |
|---|---|---:|---:|---:|---:|
| forex majors | **sweep alone** | 1881 | **−0.434** | −13.56 | **0.57** |
| forex majors | sweep, control | 3422 | −0.496 | −20.68 | 0.53 |
| forex majors | fakey (sweep + W) | 320 | −0.161 | −1.97 | 0.92 |
| forex majors | inside bar (no sweep) | 2669 | −0.374 | −14.07 | 0.61 |
| forex all | **sweep alone** | 4897 | **−0.446** | −22.92 | **0.55** |
| forex all | fakey | 897 | −0.201 | −4.24 | 0.80 |
| forex all | inside bar | 6491 | −0.386 | −22.87 | 0.59 |
| commodities | **sweep alone** | 2768 | **−0.201** | −5.56 | **0.77** |
| commodities | fakey | 338 | −0.035 | −0.45 | 1.32 |
| commodities | inside bar | 4908 | −0.137 | −6.03 | 0.85 |

**The sweep in isolation is the worst setup tested, not the best.** It is
beaten by the inside-bar breakout, which demands no sweep at all, in all
three universes. The hypothesis was wrong.

What the ordering actually tracked is **selectivity**. The fakey fires 320
times where the sweep alone fires 1881 and the inside bar 2669; it is the only
setup here that requires four conditions in sequence. Whatever it is finding,
the sweep is a component of it rather than the cause — and the most likely
active ingredient is the one thing the isolated sweep lacks: the **reclaim**,
a close back above the reference candle's high, which is confirmation that
the recovery is real rather than a bounce in progress.

### One small real effect

The control run drops the "closes back inside" requirement, turning the setup
into "price traded below a pivot". Requiring the recovery close is worth:

| Universe | Control | With recovery close | Gain |
|---|---:|---:|---:|
| forex majors | −0.496 | −0.434 | +0.062 R |
| forex all | −0.494 | −0.446 | +0.048 R |
| commodities | −0.263 | −0.201 | +0.062 R |

Consistent in sign and size across three independent universes and ~16,000
trades, at roughly two standard errors. That is a genuine effect — and about
an order of magnitude smaller than what would be needed to matter.

---

## Why it fails intraday

Measured on Nifty 200, net of intraday costs and slippage.

**15m, 60 trading days (2026-08-24 → 2026-11-19):**

| Trend filter | Trades | Win% | Expectancy | Profit factor | Net |
|---|---:|---:|---:|---:|---:|
| none | 454 | 38.1% | −0.196 R | 0.83 | −2,18,815 |
| ema_stack | 415 | 37.3% | −0.204 R | 0.79 | −2,38,862 |
| swing_structure | 259 | 42.1% | −0.105 R | 1.01 | +4,459 |
| htf_daily | 385 | 40.3% | −0.174 R | 0.85 | −1,53,847 |

**60m intraday-constrained, 2 years (728 sessions)** — square-off at 15:15,
entry cutoff 14:30:

| Trend filter | Trades | Win% | Expectancy | Profit factor | Net |
|---|---:|---:|---:|---:|---:|
| none | 777 | 40.0% | −0.113 R | 0.71 | −7,74,878 |
| ema_stack | 451 | 38.8% | −0.159 R | 0.66 | −5,32,366 |
| swing_structure | 197 | 38.6% | −0.175 R | 0.64 | −2,36,205 |
| htf_daily | 290 | 39.7% | −0.142 R | 0.72 | −2,65,288 |

This configuration is handicapped by construction, and the diagnostic says so:
**average hold 2.6 bars, with 223 of 290 exits forced by the bell.** Seven bars
a session is not enough room for a four-bar pattern plus a move.

**60m as a swing strategy, 2 years** — overnight carry, no cutoff, 30-bar cap:

| Trend filter | Trades | Win% | Expectancy | Profit factor | Net |
|---|---:|---:|---:|---:|---:|
| none | 1995 | 36.3% | −0.097 R | 0.89 | −14,34,195 |
| ema_stack | 1560 | 36.0% | −0.105 R | 0.89 | −11,77,878 |
| swing_structure | 974 | 37.6% | −0.095 R | 0.90 | −6,48,495 |
| htf_daily | 1247 | 35.8% | −0.118 R | 0.87 | −10,55,771 |

Removing the bell helps materially (PF 0.70–0.75 → 0.87–0.90) and confirms
square-off was a real handicap, not an excuse. It does not reach profitability,
on a 974–1,995 trade sample across two years.

### Overnight gaps are what break the hourly version

Exit breakdown for `swing_structure` above:

| Exit | Trades | Avg R | Net |
|---|---:|---:|---:|
| target | 241 | +1.919 | +42,91,699 |
| stop | 505 | −1.078 | −49,70,108 |
| **gap_stop** | **76** | **−2.068** | **−13,76,907** |
| gap_target | 40 | +2.497 | +9,44,750 |
| max_hold | 106 | — | — |

A stop cannot execute across a gap. You intend to risk 1R and actually lose
**1.9× that** when the market gaps against you overnight. Net gap contribution
is −4,32,157 against a gross loss of −3,44,795 — **the gaps alone exceed the
entire gross loss.** Remove them and the strategy is roughly break-even gross,
at which point costs finish it.

That is the structural reason this setup does not transfer to 1H on NSE: the
timeframe forces you to hold overnight, and holding overnight breaks the stop
the setup depends on.

A target sweep in swing mode (2R/3R/4R/6R) sits flat at PF 0.89–0.92 with no
trend — which also means the "wider targets help" pattern seen at 15m was
noise, not a real effect. It is not reported as a finding above for that reason.

### A small fixed-percent target makes it worse, not better

Taking 1–2% and running is the obvious thing to try. Tested as
`risk.target_mode: percent` on 15m, `swing_structure`:

| Target | Trades | Win% | Reward:risk | Needs | Expectancy | PF |
|---:|---:|---:|---:|---:|---:|---:|
| 0.5% | 310 | 52.9% | 0.62 R | 61.8% | −0.167 R | 0.76 |
| 0.75% | 287 | 45.3% | 0.92 R | 52.0% | −0.181 R | 0.75 |
| 1.0% | 280 | 43.9% | 1.23 R | 44.8% | −0.145 R | 0.86 |
| 1.5% | 262 | 42.7% | 1.85 R | 35.0% | −0.129 R | 0.91 |
| 2.0% | 257 | 41.2% | 2.47 R | 28.8% | −0.101 R | 0.99 |
| 3.0% | 252 | 41.3% | 3.68 R | 21.4% | −0.063 R | 1.03 |

Monotonic, and the wrong way round. The win rate *does* climb as the target
drops — 41% up to 53% — which is why the idea feels right. It just never
climbs fast enough to pay for the collapsing payoff, because the stop stays
out at the LL low while the target shrinks.

Hourly swing makes the point even more sharply: a 0.5% target wins **66.7%**
of 1,221 trades and still loses ₹10,12,203, because it needs 70.2%.

**Pairing a small target with a tight stop does not rescue it.** Restricting to
setups whose stop is close (1% target, varying `max_risk_pct`):

| Max stop | Trades | Win% | Reward:risk | Expectancy | PF |
|---:|---:|---:|---:|---:|---:|
| 0.5% | 37 | 24.3% | 2.54 R | −0.488 R | 0.46 |
| 0.75% | 125 | 36.0% | 1.87 R | −0.253 R | 0.74 |
| 1.0% | 193 | 38.3% | 1.59 R | −0.204 R | 0.78 |
| 1.5% | 255 | 44.3% | 1.33 R | −0.139 R | 0.90 |

Tighten the stop and the win rate collapses — you get taken out by noise
before the move. Widen it and the payoff dies. There is no setting in between
where the pattern reliably produces a 1–2% move; the `reward:risk given` and
`needs` columns in every report exist to make that visible at a glance.

Every configuration has negative expectancy in R. Three findings behind that:

**Costs are the whole story.** Gross P&L hovers around zero; charges run
64–194% of gross. A round trip costs ~0.082% of turnover, and the pattern does
not reliably produce a move big enough to clear it.

**The sweep does not help.** The original spec hoped a liquidity sweep before
the final reclaim would improve the trade. Swept setups were *worse* under
three of four filters (htf_daily: −0.376 R swept vs −0.154 R un-swept). Only
swing_structure showed the opposite, on 11 trades. Keep it as a tag, not a filter.

**The one positive cell does not survive a split sample.** `swing_structure` at
a 3R target showed +35,655 over the full 60 days. Split in half:

| Window | Trades | Win% | Expectancy | PF | Net |
|---|---:|---:|---:|---:|---:|
| 2026-08-24 → 2026-10-05 | 127 | 35.4% | −0.174 R | 0.94 | −18,810 |
| 2026-10-06 → 2026-11-19 | 123 | 46.3% | −0.027 R | 1.16 | +45,946 |

The entire profit is one half of one quarter, and R-expectancy is negative in
both halves. That is what overfitting looks like, not an edge.

### What would be worth trying next

Diagnostic, not yet tested — and each needs a fresh out-of-sample window:

- Expectancy *improves* monotonically with wider targets (0.75R → 3R), and
  square-off exits are profitable (+0.22 R, PF 3.53) while the 2R target is
  reached 42 times in 385. The exit is capping winners, not protecting them.
- 355 signals under `none` were refused as `after_cutoff`. A large share of
  setups complete too late in the session to trade — the 25-bar session is
  genuinely tight for a 4-bar pattern.
- 105 refused as `risk_too_wide`: the LL low often sits >2% below entry.

---

## Why 15m and not 1H

NSE cash runs 09:15–15:30. Verified bar counts per session:

| Interval | Bars/session | Free history |
|---|---:|---:|
| 5m | 73.3 | 60 trading days |
| 15m | 24.9 | 60 trading days |
| 60m | 7.0 | 728 trading days |

The setup needs at least four bars after the LL candle. On 1H that is most of a
seven-bar session, so entries land near the bell or the setup spans sessions.
**1H is a swing timeframe here, not an intraday one.**

## The data constraint, and the cache

yfinance serves only 60 calendar days of 15m history — a single market regime,
and the binding limit on everything above.

So `BarCache` **accumulates**: each fetch is merged into what is on disk and
bars are never evicted. Run `fetch` weekly and history grows past the window no
single download could reach. The cache is the asset; the downloader just feeds it.

Two problems that creates, both handled:

- **Splits.** A 1:2 split would stitch pre- and post-split prices into a 50%
  crash that never happened. `detect_corporate_action` separates a consistent
  ratio across every overlapping bar (a split) from a few unrelated moves (an
  ordinary revision) and rescales stored history.
- **Format migration.** Installing pyarrow changes the preferred format. Reads
  accept either extension so an accumulated CSV cache never goes invisible.

---
