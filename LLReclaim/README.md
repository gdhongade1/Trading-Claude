# LLReclaim

Backtesting and scanning the **lower-low reclaim** setup on NSE equities, plus
five other setups tested alongside it.

> Downtrend → stock makes a lower low → mark that candle's high and low →
> price closes back above its high → pulls back and closes below it → closes
> above it again → long.

```bash
cd /Users/dhongadg/Ganesh/P_Data/Trading/Trading-Claude/LLReclaim
```

Every measurement behind the defaults is in **[RESEARCH.md](RESEARCH.md)**.
Nothing transmits anywhere without `--send`.

---

## Every day

```bash
./scripts/daily.sh                    # fetch 1d + 1wk + 60m, advance the paper book, alert
./scripts/daily.sh --send --via=callmebot      # the same, but actually send
```

Run after the close — NSE closes 15:30 IST and the daily bar settles a few
minutes later, so 16:30 is safe. It takes the universe from
`config/settings.yaml`, not a flag, and exits non-zero if a step fails.

`60m` was added on 18-Dec-2026. Until then it had no scheduled owner: it was
refreshed only as a side effect of running `cpr.py swing`, so on days nobody ran
a swing scan it stopped. It was found with `1d` current through the 17th and
`60m` stopped on the **15th**, which left every hourly average spanning a
two-session hole — correct arithmetic over the wrong window, with nothing
raised. ScannerApp also settles it at 16:15; the overlap is deliberate and
harmless, since merging never evicts.

---

## Data

```bash
python3 llr.py doctor                 # dependencies, config and cache health
python3 llr.py universe               # list the tradeable universe
python3 llr.py universe --refresh --index nifty500   # re-pull NSE constituents
python3 llr.py fetch --interval 1d  --index nifty500 # accumulate daily bars
python3 llr.py fetch --interval 60m --index nifty500 # hourly
python3 llr.py fetch --interval 15m --index nifty500 # intraday
```

The cache **accumulates** — every fetch adds and never evicts, so it reaches
further back than any single download can. It lives in `data/`, is gitignored,
and is worth backing up.

It also **holds only settled bars**. yfinance returns the forming candle as the
last row, so a fetch during market hours would otherwise write a half-built bar
that nothing downstream can tell from a real one — and this cache is read by
every scanner and every backtest across four projects. `merge` refuses any bar
whose period has not closed, and says so:

```
RELIANCE 60m: held back 1 forming bar(s) (2026-12-18 14:15) - not yet closed
```

So `llr.py fetch` is **safe to run at any hour**. Nothing is lost: the bar
arrives on the next fetch after it finishes. Only the tail is trimmed — an
incomplete bar mid-series is a provider fault, not a forming candle, and dropping
interior rows would punch a hole that looks like a missing session. The
arithmetic is in `llreclaim/bars.py` (`bar_end`, `bar_is_complete`,
`drop_forming`), which is also what CPR and ScannerApp read, so the writer and
the readers cannot disagree about whether a bar is finished.

| flag | meaning |
|---|---|
| `--interval` | `5m` `15m` `60m` `1d` `1wk` `1mo`, or `D`/`W`/`M` |
| `--index` | `50`/`100`/`200`/`300`/`400`/`500`, or a full name like `fno`, `forex_all` |
| `--symbol` | specific symbol(s) instead of a universe |
| `--extend` | *(universe)* rebuild `top300`/`top400` from the cache by traded value |
| `--lookback-days` | *(fetch)* override the configured history depth |

---

## Live setups

```bash
python3 llr.py scan --interval 1d --preset daily          # every live setup
python3 llr.py scan --interval 1d --preset daily --all    # include far-from-trigger
python3 llr.py alert                                      # dry run, console
python3 llr.py alert --via callmebot --send               # actually send
python3 llr.py alert --force                              # ignore the sent-log
python3 llr.py paper                                      # advance the paper book
python3 llr.py paper --status                             # show it without advancing
```

`scan` never de-duplicates — use it for daily review. `alert` records to the
sent-log only after a **successful** send, so dry runs keep showing everything
until you send for real; after that use `--force` to see suppressed items.

| flag | meaning |
|---|---|
| `--preset` | `intraday` \| `swing` \| `daily` \| `forex` — sets holding period and costs. Required for daily |
| `--trend-filter` | `none` \| `ema_stack` \| `swing_structure` (default) \| `htf_daily` \| `weekly_daily` \| `all` |
| `--near` | *(scan)* how close counts as "about to trigger" (default 3%) |
| `--via` | *(alert)* `console` \| `callmebot` \| `twilio` |
| `--send` | *(alert)* actually transmit; without it this is a dry run |

The paper book is `data/paper_book.json`. It fills at the next session's open
and is managed day by day through the **same** functions the backtest uses, so
the live book cannot quietly diverge from the backtested rules. Miss a week and
it catches up correctly rather than marking everything to the latest price.

---

## Backtest

```bash
python3 llr.py backtest --interval 1d --preset daily          # the headline result
python3 llr.py backtest --interval 1d --preset daily --trend-filter all
python3 llr.py backtest --interval 1d --preset daily --direction both
python3 llr.py backtest --interval 1d --preset daily --from 2020-01-01 --to 2022-12-31
python3 llr.py backtest --interval 1d --preset daily --set risk.target_r=3.0
python3 llr.py backtest --interval 60m --index forex_all --preset forex --session london_ny
```

| flag | meaning |
|---|---|
| `--direction` | `long` (default), `short`, `both` |
| `--session` | UTC entry window: `all` \| `london` \| `newyork` \| `london_ny` |
| `--from`, `--to` | restrict the period, for out-of-sample splits |
| `--set KEY=VALUE` | override any config value for one run |
| `--no-csv` | console output only |

---

## Portfolio and risk layer

```bash
python3 llr.py portfolio --index nifty500 --monthly    # CAGR, drawdown, Sharpe, months
python3 llr.py portfolio --index nifty500 --ablate     # does each risk control earn its place?
python3 llr.py portfolio --index nifty500 --target-dd 15
```

| flag | meaning |
|---|---|
| `--ablate` | measure each risk control separately, then together |
| `--target-dd` | report the risk-per-trade that would have held max drawdown to this % |
| `--monthly` | monthly returns table |
| `--index-symbol` | the index used by the regime gate |

---

## The other setups

Each takes `--interval`, `--index`, `--symbol`, `--preset`, `--from`/`--to`,
`--set` and `--no-csv`.

```bash
python3 llr.py inside-bar --interval 15m --htf 1d --preset intraday   # HTF box, LTF breakout
python3 llr.py rsi-ma --interval 15m --preset intraday --direction both
python3 llr.py volume-breakout --interval 60m --preset intraday       # 20-bar max volume
python3 llr.py expansion --interval 15m --preset forex                # two expanding marubozu
python3 llr.py bracket --interval 15m --preset swing                  # both sides of a big candle
python3 llr.py cpr --index fno --max-width 0.20                       # end-of-day CPR watchlist
```

`--sweep` on `bracket`, `volume-breakout` and `expansion` varies their
thresholds and prints the surface instead of one result.

---

## Tests

```bash
python3 -m pytest tests/ -q                # 503 tests, no network
python3 -m pytest tests/test_levels.py -v  # one module
```

---

## What the research concluded

Full workings in **[RESEARCH.md](RESEARCH.md)**. Short version:

| setup | verdict |
|---|---|
| LL reclaim, **daily long**, `swing_structure`, Nifty 500 | **Works.** +0.228 R/trade over 777 portfolio trades, t = +4.11, PF 1.35, net of delivery costs. Beats a random-entry control in all four sub-periods |
| LL reclaim, intraday 15m/1H, either direction | No. Costs exceed the move |
| Inside-bar breakout (15m box, 15m execution) | No. −0.208 R over 17,255 trades |
| RSI pullback in a daily MA stack | No |
| Volume breakout on 1h | Signal is real, and about one-seventh the size of the toll |
| Marubozu retracement, forex 60m | No. −0.33 to −0.35 R, t ≈ −7 |
| Three expanding marubozu on 3m gold | The pattern does not occur. The two-candle version occurs and loses |
| Absorption / institutional accumulation from OHLCV | Not detectable; the footprint runs backwards |
| "1% a day" | Not achievable. See the section of that name |

Two cautions that apply to the whole repo: the universe is **Nifty 500** and
the default filter is `swing_structure` — the older `weekly_daily` headline
breaks on the wider universe. And only the daily long setup has survived a
control group; everything else above is recorded so it does not get re-tested.

---

## Design

```
IBarSource ──> BarCache ──> to_bars() ──> LLReclaimEngine ──> BacktestRunner
(yfinance,     (parquet,     the only      (pure: Bars in,     (fills, costs,
 broker        accumulating) pandas        Signals out)         square-off)
 later)                      boundary
```

The engine is pure — no pandas, no I/O, no clock — so every transition is
tested against hand-built candle sequences. The same engine drives the
backtest, the scanner and the paper book.

**Anti-lookahead guards**, each with a test that fails loudly if broken:
pivots are reported only once `strength` bars have closed past them; fills are
the next bar's **open**; daily filters shift their verdict one session; a bar
spanning both stop and target books the stop and the affected share is printed;
size is capped at a share of the entry bar's volume.

---

## Not built

Broker execution. `IBarSource` and a future `IBroker` are the seams. SEBI
tightened the retail algo framework in 2025 — API orders are tagged and
registered through your broker. Confirm the current process before going live.

**Nothing here is financial advice.**
