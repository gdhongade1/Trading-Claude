# Bulk_Deals_Claude

Institutional bulk/block deal intelligence for Indian equities. A rebuild of the
`Bulk_deals/` pipeline that fixes the data-integrity defects found in review and
adds a ledger, market data, calibrated levels and an event study.

The original `Bulk_deals/` folder is untouched. This one runs independently.

---

## Daily workflow

```bash
cd Bulk_Deals_Claude

# 1. Drop today's Trendlyne export into DailyDeals/ then:
python3 bulk.py scan

# 2. For anything flagged, download its deal history into StockDeals/ then:
python3 bulk.py deepdive

# 3. Weekly, once the ledger has ~30+ resolved events:
python3 bulk.py backtest        # measures forward returns, recalibrates targets/stops

# One-off, to give the above something to measure:
python3 bulk.py backfill        # load years of history from Backfill/
python3 bulk.py simulate        # trade the verdicts point-in-time, net of costs

# Anytime:
python3 bulk.py watchlist                          # what's open
python3 bulk.py watchlist --set BIOCON ENTERED --note "half size at 388"
python3 bulk.py ledger --stock Biocon              # full history on file
python3 bulk.py doctor                             # environment check
```

Every command accepts `--dry-run` (analyse, write nothing, archive nothing) and
`--offline` (skip market data). Run from any directory — paths anchor to the
project root, not the shell's working directory.

Scheduling is deliberately manual. Once you've run it by hand for a few weeks
and trust the thresholds, a `launchd` job is a ten-line addition.

---

## What each command does

### `scan` — the daily filter

Reads **every** file in `DailyDeals/` (no filename is hardcoded), then:

- deduplicates the feed (see *Data integrity* below)
- classifies every counterparty into a tier
- drops same-day round trips (churn), comparing aggregated buys to aggregated sells
- keeps CONVICTION-tier purchases worth **≥ ₹25 crore** — rupee value is the
  primary filter, not `Traded %`
- enriches survivors with live price, % of 20-day ADV and % of equity
- writes `Results/daily/<date>_scan.{md,json}`, records the deals and signals in
  the ledger, updates the watchlist, then archives the input

Why value and not `Traded %`: in a typical sheet **88% of all rows** clear 0.5%
of equity, because they are microcap operator trades. Of the ten genuine Tier-1
institutional purchases in the 2026-09-09 file, the largest was **0.4543%** — the
old 0.5% alert would have fired zero times on the deals that mattered.

### `deepdive` — the per-stock analysis

Reads every sheet in `StockDeals/`, inferring the ticker from the filename
(override with `--ticker`). Produces, per stock:

- a **data audit** — rows in, rows collapsed, and every sanity check
- **market context** — last price, 20-day ADV, market cap
- a **conviction score** (0–100, graded A–D) across five components
- **accumulators** rolled up by fund family, with sessions and weighted cost
- **buy-side mix by tier**, so agency money is visibly separate from real money
- **supply-side classification** — who sold, and what that implies
- a **trade matrix** with an explicit accept/reject verdict
- **structural days** ranked by capital genuinely transferred

Output goes to `Results/stocks/<TICKER>/` as `.txt`, `.md`, `.html` and `.json`,
both timestamped and as `latest.*`. TradingView levels land in
`Results/tradingview/`.

### `backtest` — the event study

Takes every conviction purchase in the ledger, measures what the stock did over
the next 1/5/20/60 trading days both absolutely and against NIFTY, and reports
median favourable and adverse excursion.

Only **fully resolved** events count — one that has not yet had `max(horizons)`
bars to run would contribute a truncated excursion and drag the fit toward zero.
Once there are `backtest.min_events` (default 30) of them it writes
`data/calibration.json`, and `deepdive` stops using the hardcoded 8%/12% targets
in favour of measured ones. Below that threshold it says so and leaves the
configured defaults alone.

Calibration is **walk-forward**. The previous version fitted on every event and
then handed the result to `levels.py`, which used it to generate the very trades
the next fit would measure — the targets could not be wrong, because they were
defined by the outcomes they were meant to predict. Each row of the walk-forward
trace now uses only events that had resolved before its date, so a target that
swings between rows is visibly being fitted to noise. Per-symbol calibration is
off by default (`backtest.per_symbol`): no single stock will realistically
produce enough blocks to fit its own stop.

Statistics computed from fewer than `backtest.min_report_n` (10) observations
are withheld rather than printed. A "+11.09% at T+60" from one event is not a
statistic.

### `backfill` — years of history in one go

`scan` is a daily ritual that raises signals and moves the watchlist on. None of
that makes sense when loading eight years at once. `backfill` does the other
half — load, clean, dedupe, classify, store — reading date-range exports from
`Backfill/`. It is re-runnable; overlapping downloads collapse on the ledger key.

Its coverage table is the point: sessions and conviction events per year. **The
gaps in it are the gaps in every conclusion the simulator reaches.**

### `simulate` — the strategy, not the phenomenon

`backtest` measures what a stock did after a block, from that day's close. That
is not the strategy: `levels.py` never buys the close, it rests a limit at an
institutional rung that usually sits *below* the market — which is exactly what
a `WAIT` verdict means. A favourable excursion measured from the wrong entry
price says nothing about the expectancy of the right one.

`simulate` runs the real rule, point-in-time:

1. at the signal date, using only deals and bars dated **on or before it**,
   rebuild the verdict via the same `compute_levels` the live pipeline uses
2. if the verdict is tradeable, rest a limit at the rung for `fill_window_days`
3. manage the fill to the stop, the target or `max_hold_days`
4. charge STT, stamp duty, exchange and SEBI fees, GST and slippage on both legs

Four rules keep it honest, each pinned by a test in `tests/test_simulate.py`:

| rule | why |
|---|---|
| every frame sliced to `date <= signal_date` | `deep_dive` legitimately reads the whole file because it looks at today; reusing that here would price a 2021 ladder against a 2026 close |
| when one bar spans stop and target, **the stop wins** | daily bars cannot order the two, and assuming the loss is the only defensible read |
| the entry bar itself can stop you out | the limit fills on the way down; if that same bar keeps falling through the stop, the trade was dead that afternoon |
| a split inside the holding period voids the trade | bars are unadjusted so they stay comparable with deal prices; a bonus issue would otherwise book as a 50% loss |

It reports expectancy with a **cluster bootstrap that resamples stocks, not
trades** — three Meesho blocks in a month are one piece of evidence, not three —
and compares the result against the same trade geometry placed on **random
dates**. If the signal does not beat that control, the returns are coming from
the stop/target geometry rather than from the bulk-deal information, and the
report says so in those words.

Output lands in `Results/simulate/` as a report, a trade blotter, the control
book and a JSON bundle.

---

## Data integrity

The feed misreports volume in three distinct ways. All three are handled in
`bulkdeals/data_loader.py`, and each is pinned by a regression test.

**1. One trade, reported many times.** ICICI Prudential MF's single 18,437,500-share
Biocon purchase on 2026-07-14 appears three times — BSE/Block, NSE/Bulk, NSE/Block.
Row-level dedupe on `(stock, client, date, action, price, quantity)` collapses it.
Without this, that buyer reads 2.4× its real size.

**2. Roll-up plus components.** A client's aggregate `Bulk` disclosure and the
individual `Block` trades composing it are both published. On Biocon 2026-09-09
Activ Pine's Bulk row (16,581,180) and its own Block rows (10,754,166) were both
counted, inflating the sell leg 65% against a buy leg of exactly 16,581,180.
When the Bulk total covers the Block total, the components are dropped — and the
legs then reconcile exactly.

**3. Asymmetric legs.** Even after both collapses the two sides sometimes differ,
because the exchanges publish different counterparty lists. The transferred
quantity is therefore `min(buy_leg, sell_leg)`, never `total / 2`. On Meesho
2026-08-04 the buy leg is 104,800,000 and the sell leg 209,600,000; halving the
combined total gives 157,200,000, which is wrong in both directions. The correct
figure is **104,800,000**.

Entity names are normalised before any of this: `MATUAL FUND` → `MUTUAL FUND`,
`INSURANCECOMPANY LTD.` and `INSURANCE COMPANY LIMITED` become one entity, and
14 separate Fidelity vehicles roll into one `FIDELITY` family. Stock names are
normalised too, so the scanner's "Biocon Ltd." and the deep dive's "Biocon" are
one company in the ledger.

Every report carries a data audit. Absorption is also cross-checked against
market cap, but be clear about what that catches: the old pipeline's inflated
Biocon figure was ₹4,780 crore against a ₹63,600 crore market cap — 7.5%, which
looks unremarkable. The mcap check only catches gross feed corruption. What
actually catches duplication is the row-level dedupe and the buy/sell leg
reconciliation, both of which fire loudly on this data.

---

## Input hygiene

Two hazards the scanner handles for you, but worth recognising in the output:

**Repeat downloads.** A browser names a second download `... (1).xlsx`. With both
copies in `DailyDeals/` at once, every rupee figure would double. The scanner
deduplicates across files as well as within them and prints
`N repeat-download rows removed` when it fires. If you see that line the numbers
are still right — just tidy the folder.

**Mixed export types.** Trendlyne's insider/SAST export looks similar but carries
`Post Transaction Holding` and `Period` instead of a deal date. It is recognised
on sight and routed to the insider pipeline (see below) rather than being parsed
as a deal sheet. Any other unrecognised layout is named, skipped, and moved to
`DailyDeals/unsupported/` so it does not fail again every evening.

## Insider / SAST disclosures

Trendlyne's **Insider Trades** export is a second, complementary feed. Drop it in
`DailyDeals/` alongside the bulk-deal sheets — `scan` recognises it by its
columns and routes it to its own table. One folder, one command.

It answers what the bulk-deal sheet cannot: *what are the people running the
company doing with their own shares?* It carries a `Client Category` column, so
promoter identity is **stated rather than guessed**. Where it exists, reports say
`VERIFIED from SAST filings` instead of `NOT VERIFIED`.

The `Mode` column decides whether a row means anything:

| Mode | signal | counts toward the verdict? |
|---|---|---|
| Market Purchase | `OPEN_MARKET_BUY` | **yes** — insider spent their own money |
| Market Sale | `OPEN_MARKET_SELL` | **yes** — insider took money off the table |
| Allotment / ESOP | `ALLOTMENT` | no — preferential issue, price often 0.00 |
| Gift, Inter-se-Transfer | `TRANSFER` | no — reshuffling inside the family |
| Scheme of Arrangement | `CORPORATE_ACTION` | no |
| Pledge Creation | `PLEDGE` | no, but flagged as a **risk** |

Counting every "Acquisition" as bullish would have read 35 buys in one day's
sheet when only 26 were real purchases. The verdict uses promoter open-market
rows only; everything else is listed under "Excluded from the verdict".

Effect on a setup:

- **Promoters selling** (verified) → hard veto, same as bulk-deal promoter selling
- **Promoters buying** → noted as corroboration: insiders and institutions on the
  same side is the strongest combination this pipeline can find
- **Pledged promoter stock** → flagged; it can be force-sold if the price falls

Insider rows live in their own `insider_trades` table and are never summed with
bulk deals — one is a trade on a day, the other a holding change over a period.

## Investor tiers

Tiers are defined in `config/institutions.yaml` and evaluated in order.

| tier | meaning | counts toward levels? |
|---|---|---|
| `CONVICTION` | domestic MF/insurance, sovereign funds, long-only FII vehicles | **yes — only these** |
| `AGENCY` | broker, arbitrage, ODI/P-note desks holding against a derivative | no |
| `HEDGE` | hedge funds, master funds | no |
| `EXIT` | PE / VC / pre-IPO holders | no (flags overhang when selling) |
| `STRATEGIC` | corporate or strategic holders | no (flags overhang when selling) |
| `PROMOTER` | promoter, founder, director, family vehicles | no (hard red flag) |
| `OTHER` | unclassified | no |

This split matters. In the old Meesho report the #1 "long-term accumulator" was
Societe Generale, and 4 of the top 10 were broker/ODI desks — they hold shares
against a derivative for somebody else, and they were contaminating the cost
basis that every level depended on.

When a report says a large share of value is unclassified, add a pattern to
`config/institutions.yaml`. Check your work with:

```bash
python3 bulk.py classify "SOME NEW FUND NAME LLP"
```

---

## Levels, and why a report can say REJECT

Levels are computed **only** from CONVICTION-tier purchases, using
quantity-weighted percentiles so one odd-lot print cannot move them.

- **buy zone** — 25th to 75th weighted percentile of conviction purchase prices
- **entry reference** — the zone high, i.e. the worst realistic fill
- **hard stop** — the 10th weighted percentile, less a buffer
- **targets** — calibrated from the event study when available, else config
- **verdict** — one of four:

| verdict | meaning |
|---|---|
| `ACCEPT` | price is at or inside the zone and reward/risk clears 1.5:1 |
| `WAIT` | levels are sound but price has left the zone — valid only on a pullback |
| `REJECT` | reward/risk below floor, stop beyond 12%, price past Target 1, or promoter selling |
| `NO DATA` | no conviction-tier purchases in the window |

`WAIT` exists because an entry reference you cannot reach is not a trade. When
Gland Pharma traded at ₹2,922 against a zone topping out at ₹2,826, the zone R:R
of 4.00:1 was unattainable; buying at market gave **0.86:1**. Reports now print
that "if bought now" figure alongside the zone figure so chasing is visibly bad.

**Promoter selling is a veto.** The party with the best information reducing its
own stake outweighs a clean buy side. Promoter identity cannot be inferred from a
name — "Fosun Pharma Industrial Pte Ltd" reads like any corporate until you know
it controls Gland Pharma — so declare them per stock under `promoters:` in
`config/institutions.yaml`. Turn the veto off with
`levels.reject_on_promoter_selling: false`.

### Position sizing

Configured in `risk:` and reported as both a share count and the rupee cost of
being stopped out. Three constraints apply, smallest wins:

| constraint | default | effect |
|---|---|---|
| `per_trade_investment_inr` | ₹10,000 | target deployment per position |
| `max_loss_per_trade_pct` | 3.0% of ₹1,00,000 = ₹3,000 | hard ceiling on a stop-out |
| `max_position_pct_of_adv` | 5% of 20-day ADV | keeps the position exitable |

At a ₹10,000 position the loss ceiling only binds if the stop sits more than 30%
below entry, which `levels.max_risk_pct` (12%) already rules out — so in practice
it's a backstop and the investment target governs. Current examples: Biocon 25
shares at ₹400 risks ₹567 (0.57% of capital); Meesho 48 shares at ₹206.30 risks
₹1,153 (1.15%).

The old Meesho stop of ₹160.22 traced to a single **sell** print by a departing
pre-IPO holder three months earlier, and paired a 20% risk with a 5.4% target —
0.27:1. The gate now says so out loud instead of printing a green tick.

A grade-A stock with a REJECT verdict is a normal, useful result: strong
accumulation, bad entry today. Watch it; don't buy it.

---

## Layout

```
Bulk_Deals_Claude/
├── bulk.py                     entry point
├── config/
│   ├── settings.yaml           every threshold — never edit code for these
│   ├── institutions.yaml       tier rules and fund families
│   └── symbols.yaml            stock name -> exchange symbol overrides
├── bulkdeals/
│   ├── data_loader.py          load -> clean -> DEDUPE -> classify  (start here)
│   ├── backfill.py             bulk historical ingest + coverage census
│   ├── simulate.py             point-in-time strategy simulation
│   ├── stats.py                expectancy, cluster bootstrap, control test
│   ├── entities.py             name normalisation, families, tiers
│   ├── sanity.py               the checks that appear in every report
│   ├── ledger.py               SQLite history — the cross-run memory
│   ├── market_data.py          yfinance with caching and offline fallback
│   ├── levels.py               zone, stop, targets, R:R gate, position sizing
│   ├── scoring.py              conviction score
│   ├── narrative.py            structural days, supply classification
│   ├── daily_scanner.py        engine 1
│   ├── deep_dive.py            engine 2
│   ├── backtest.py             event study + calibration
│   ├── reporting.py            txt / md / html / json renderers
│   ├── tv_export.py            TradingView CSV + Pine
│   └── watchlist_state.py      what's open, entered, dismissed
├── DailyDeals/  StockDeals/    inputs (each with done/)
├── Backfill/                   date-range history, never archived
├── Results/                    daily/, stocks/, tradingview/, backtest/, simulate/
├── data/                       deals.sqlite, watchlist_state.json, calibration.json
└── tests/                      144 regression tests
```

## Setup

```bash
python3 -m pip install -r requirements.txt
python3 bulk.py doctor
python3 -m unittest discover -s tests
```

Tune everything in `config/settings.yaml`. The knobs you'll touch first:
`scanner.min_deal_value_inr`, `deepdive.lookback_days`, `levels.min_reward_risk`,
and the `risk:` block (defaults: ₹1,00,000 account, ₹10,000 per trade, 3% max
loss per trade).

The `costs:` block drives the simulator. `slippage_pct` (0.20% per leg) is an
assumption rather than a measurement, and results are sensitive to it — if you
have fills of your own, set it from them.

---

## Reading a simulation result

Three questions, in order. Skipping to the third is how backtests mislead.

1. **Is there enough evidence?** Below `simulate.min_report_n` filled trades the
   report leads with a warning and every figure under it is illustration, not
   result. The bootstrap resamples *stocks*, so the number that governs the
   interval is the stock count, not the trade count.
2. **Does the interval exclude zero?** A point estimate with no error bar is the
   most common way a backtest lies. If the 95% CI straddles zero the honest
   conclusion is "not demonstrated", whatever the mean says.
3. **Does it beat the control?** Same stops, same targets, same holding period,
   random dates. If the difference interval includes zero, the money is coming
   from the trade geometry rather than from knowing who bought.

The report also states where the stop came from. When the ladder finds only one
institutional cost base there is no deeper shelf to hide the stop under, so
`levels.stop_buffer_pct` is used instead — a flat configured number. Watch that
row: a flat stop against a flat target makes reward/risk arithmetically constant,
and the `min_reward_risk` gate cannot then reject anything.

---

Levels derive from disclosed institutional activity. Not investment advice.
