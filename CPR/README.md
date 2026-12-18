# CPR

Central Pivot Range watchlists for NSE: a narrow-CPR scanner and an hourly
swing scanner.

```bash
cd /Users/dhongadg/Ganesh/P_Data/Trading/Trading-Claude/CPR
```

Reads LLReclaim's bar cache; refreshes it automatically when sessions are
missing. Weekly and monthly bars are derived from the daily series.

---

## scan — narrow CPR for the next period

```bash
python3 cpr.py scan                                  # daily CPR, for tomorrow
python3 cpr.py scan -i W                             # weekly CPR, for next week
python3 cpr.py scan -i M                             # monthly CPR, for next month
python3 cpr.py scan -d 2026-12-06                    # as it stood on that date
python3 cpr.py scan -i D -d 2026-12-06 --max-width 0.100
python3 cpr.py scan --index nifty500 --csv
```

| flag | meaning |
|---|---|
| `-d, --date` | find stocks for the period AFTER this date (default: today) |
| `-i, --interval` | `D` daily, `W` weekly, `M` monthly (default `D`) |
| `--index` | universe: `fno` (default), `nifty50/100/200/500`, `top300/400` |
| `--symbol` | one or more specific symbols instead of a universe |
| `--max-width` | narrow = CPR width below this % of close |
| `--max-pctile` | narrow *relative* to that stock's own recent periods |
| `--no-narrow` | drop the narrow condition entirely |
| `--side` | `any` = narrow CPR only (default), `long`/`short` also require close beyond the CPR and every SMA |
| `--smas` | SMA periods, in bars of the chosen interval (monthly = months) |
| `--limit` | rows to print |
| `--csv` | also write the watchlist to `reports/` |

---

## swing — hourly swing scanner, five filters

```bash
# Nine lists: filters 1-4 run once for LONG (price above the levels) and
# again for SHORT (below them), plus the squeeze, which has no direction and
# so is printed once. Hourly bars, hourly 20/50/200 SMAs, weekly CPR.
# Trimmed to what is tradeable — see "what a default run does" below.
python3 cpr.py swing

# The same nine lists as they stood at the close of 7 Dec, not today.
python3 cpr.py swing -d 2026-12-07

# Long side only, and only filter 1 (closed above the CPR and all three SMAs).
python3 cpr.py swing --side long -f full

# Only names whose breakout happened TODAY. Default is today or yesterday.
python3 cpr.py swing --fresh-sessions 0

# Measure the 20/50/200 on DAILY bars instead of hourly. Different filter:
# a daily 200 SMA is ~10 months of trend, an hourly one is ~33 sessions.
python3 cpr.py swing --sma-basis 1d

# Every name that meets each filter's definition, with no trimming at all —
# the raw counts, usually far too long to act on.
python3 cpr.py swing --no-trim

#e.g.  stocks above cpr, sma's and close date is today
python3 cpr.py swing --side long -f full --fresh-sessions 0

```

| filter | what it finds (long side; short is the mirror) |
|---|---|
| 1 `full` | closed above the weekly CPR **and** all of the 20/50/200 SMA |
| 2 `below_200` | above the CPR and the 20/50, but not yet past the 200 |
| 3 `pullback` | was above everything, then retraced back to a support |
| 4 `under_monthly` | above everything weekly, still short of the monthly CPR |
| 5 `squeeze` | CPR and all SMAs clustered tight, price sitting inside them |

Filters 3 and 4 are **subsets of 1** — a name beyond every weekly level appears
in 1, and in 3 or 4 as well if it qualifies. `--exclusive` strips those names
out of 1.

### What a default run does

`cpr.py swing` with no flags is not "everything": each list is cut to the names
still worth acting on. The defaults, all overridable:

| | applied to | default |
|---|---|---|
| breakout age | filters 1, 2 | today or yesterday |
| distance past the barrier | filter 1 | ≤ 2% |
| distance left to the 200 | filter 2 | ≤ 3% |
| advance ÷ giveback | filter 3 | ≥ 2.0× |
| distance to the monthly CPR | filter 4 | ≤ 5% |
| cluster tightness | filter 5 | ≤ 4% |
| liquidity | all | ≥ ₹10 cr median daily value |
| concentration | all | max 2 names per NSE sector |

`--no-trim` turns off every row of that table at once.

| flag | meaning |
|---|---|
| `-d, --date` | scan as it stood at the end of this date |
| `--side` | `both` (default), `long`, `short` |
| `-f, --filter` | show only one of the five |
| `--sma-basis` | `60m` hourly averages (default), `1d` daily |
| `--smas` | SMA periods (default `20,50,200`) |
| `--fresh-sessions` | filters 1-2: breakout age in sessions — `0` today, `1` today or yesterday (default), `-1` any age |
| `--max-clear-by` | filter 1: drop names already this far past the barrier |
| `--max-to-slow` | filter 2: only names this close to the 200 |
| `--min-ratio` | filter 3: advance ÷ giveback must be at least this |
| `--support-near` | filter 3: within this % of a support |
| `--min-excursion` | filter 3: must have travelled this far from it first |
| `--max-to-monthly` | filter 4: only names this close to the monthly CPR |
| `--cluster` | filter 5: all levels within this % of each other |
| `--min-turnover` | drop thin names (default ₹10 cr median daily value) |
| `--max-per-sector` | cap each list at N per NSE sector (`0` = off) |
| `--no-trim` | show everything: disables all the caps above |
| `--exclusive` | strip filter 1 of names that also appear in 3 or 4 |
| `--limit`, `--csv` | rows to print; also write to `reports/` |

---

## Cache refresh

Both scanners refresh the bar cache before running if any weekday is missing
from it. `scan` refreshes `1d`; `swing` refreshes `60m` and `1d`.

| flag | meaning |
|---|---|
| *(default)* | refresh only when sessions are missing |
| `--refresh` | refresh first regardless |
| `--no-refresh` | never; use whatever is on disk |

A refresh that brings nothing new is assumed to be a holiday and not retried
for 30 minutes. A failed fetch is reported and the scan continues on cached
bars.

A refresh is now safe to run at any hour: `llr.py fetch` refuses to write a bar
whose period has not closed, so an intraday catch-up can no longer put a forming
candle into the shared cache. Before that guard existed, running `swing` during
market hours with a stale cache would do exactly that, and every scanner and
backtest across four projects reads those files.

### Symbols with an ampersand

Until 18-Dec-2026 this project could not read them. The writer stores `M&M` as
`M_AMP_M.parquet`; the reader here tried `M&M` and `M_M`, and its comment named
M&M and GVT&D as the cases it handled. It handled neither.

Both read as **empty** from every scan for as long as that stood — their files
were on disk the whole time, simply unreachable by the name the universe uses.
Nothing raised, because a symbol with no bars is dropped and the list comes back
one name shorter. M&M is a large, liquid F&O name, so two of 218 F&O symbols were
silently absent from every watchlist this tool produced.

`cache.symbols()` was wrong in the mirror image: it reported the stem
`M_AMP_M`, which matches no universe entry, so a symbol could appear in the
listing and still be unusable.

Both fixed, with `tests/test_cache_names.py` pinning the mangling against the
literal filenames the writer produces. The mangling is restated in `cache.py`
rather than imported, because this project deliberately has no Python
dependency on LLReclaim; those tests are the price of that choice, and this bug
is what the price is for.

Manual refresh, if you prefer:

```bash
cd ../LLReclaim && python3 llr.py fetch --index nifty500 --interval 1d
cd ../LLReclaim && python3 llr.py fetch --index nifty500 --interval 60m
```

---

## Housekeeping

```bash
python3 cpr.py doctor                  # config + data health check
python3 cpr.py universe                # list the configured universes
python3 -m pytest tests/ backtest/tests/ -q     # 107 tests, no network
python3 backtest/run.py --grid         # exit-level search for filter 1
```

Shared flags: `--set KEY=VALUE` overrides any setting for one run.

---

## Two things worth knowing before trading these lists

**A narrow CPR does not predict a trending period.** Measured over 47,892
Nifty 500 stock-days, next-period trendiness is flat (~0.44) across every
width quintile and the next move is *smaller* after a narrow CPR. It selects
calm stocks, not coiled ones.

**Only filter 1 of the swing scanner is backtested** (`backtest/README.md`):
+0.514 R in the first half of the data, +0.008 R in the second, needing a wide
(~7-8%) stop. Filters 2-5 and the entire short side are unmeasured.
