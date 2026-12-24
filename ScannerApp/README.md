# ScannerApp

Scheduled scanners over the existing Python research code, with a web UI.

The scanners themselves are not new. `CPR/cprscan`, `LLReclaim/llreclaim` and
`DowBreakout/dowbreak` already compute every condition in the requested list and
are covered by ~2,030 lines of tests. This app runs them **on a schedule**,
keeps **history**, and presents the result as a board.

```
ScannerApp/
  backend/
    app/
      session.py    which bar a scanner is handed (arithmetic from llreclaim.bars)
      live.py       intraday fetch, quarantined from the shared cache
      levels.py     one symbol's CPRs and SMAs at one instant, and at the
                    previous session's close
      registry.py   the scanners, declared as data
      runner.py     one tick: fetch, read bars once, run every scanner
      store.py      SQLite: scan_run + scan_hit
      service.py    tick orchestration and the only writer
      api.py        REST
      settle.py     post-close refresh of the shared cache
      schedule.py   APScheduler, IST, market days only
      main.py       FastAPI assembly
    tests/          400 fast + 11 parity
  frontend/         Vite + React + TypeScript
```

## Why Python and not Spring Boot

The request started as Spring Boot. Three things redirected it:

1. **The scanners exist.** The requested list needs 2,597 lines of existing,
   tested Python, not a reimplementation.
2. **yfinance is Python-only.** There is no maintained Java equivalent, and the
   fetcher handles chunked windows, split-adjustment, batching and rate limits.
3. **One language, not a split.** With the scanners and the data layer both in
   Python, one language means Python.

The payoff is that the API **imports** the scanner packages rather than shelling
out. A full F&O swing scan is 26 seconds, almost all of it reading parquet; 30
scanners re-running a CLI would take 13 minutes and would not fit between 10:10
and the 10:15 close. Importing lets `runner.py` read the bars **once** per tick
— measured at 4 reads per symbol for the hourly board, no matter how many
scanners ask.

## The constraint the design is built around

**yfinance returns the forming candle as the last row.** Verified live on
18 Dec at 12:45 IST: the 60m bar stamped 12:15 carried 374,608 volume against
1,148,154 for the completed 11:15 bar. Probed again at 13:13 the same bar read
894,595 — a candle accumulating in real time, shaped exactly like a finished one.

The schedule fires *before* each candle closes, which is right for "about to
close" scanners and a trap for everything else:

- `llreclaim/sources/cache.py:220` merges with "never evicts, new wins on
  overlap" and **no completeness guard**. An intraday fetch through it writes a
  half-formed candle into `LLReclaim/data/`, read by every scanner and every
  backtest in three projects.
- `period_is_over()` cannot help: it returns `True` for DAILY unconditionally,
  because it is date-aware, not clock-aware.
- Nothing downstream raises. A scanner handed a forming bar computes a correct
  answer about a candle that does not exist yet. That is how 213 of 215 weekly
  F&O bars came to be wrong and produced four watchlists sharing one name in
  twelve with the truth.

Two pieces answer it:

**`session.py`** — the one genuinely new primitive. `bar_is_complete(ts,
interval, now)` answers what `period_is_over` cannot: the 60m bar stamped 12:15
is forming at 12:45 and finished at 13:16. Every bar reaching a scanner comes
through it, and a scanner states which it wants:

```
Mode.CLOSED          -> last_complete_bar()   the newest finished candle
Mode.ABOUT_TO_CLOSE  -> forming_bar()         the one still being built
```

It never substitutes one for the other. An `ABOUT_TO_CLOSE` scanner run after
the close reports nothing, rather than silently becoming a copy of its twin.

**`live.py`** — intraday bars go to `backend/data/live/<interval>/`, never into
`LLReclaim/data/`. `runner.py` reads settled history from the shared cache and
overlays today at read time, in memory. The quarantine is asserted by test and
was verified live: 507 parquet files fingerprinted by `(name, mtime, size)`,
byte-for-byte identical after a successful fetch.

**`llreclaim/bars.py`** — the completeness arithmetic itself lives there, not
here. The cache writer must refuse to *write* a forming bar and the scanners must
refuse to *read* one; two copies of that rule would drift, and the drift would be
invisible because both sides would go on returning confident answers. So
`bar_end`, `bar_is_complete` and `drop_forming` are defined in the lowest layer
and `session.py` wraps them, adding only the policy difference described below.

> **One honest correction to an earlier claim.** This app does write to the
> shared cache in exactly one place: the post-close settle (`settle.py`), and
> only by invoking LLReclaim's own fetcher. The invariant is not "never writes"
> but **never writes a forming bar** — which is now enforced at the merge
> boundary for every caller in every project, not just this one.

## The schedule

IST, market days only. Configured in `backend/config/settings.yaml`.

| timeframe | fires | closed scanners read | forming scanners read |
|---|---|---|---|
| hourly | **:10 and :18**, 10 through 14, plus 15:05 | see below | see below |
| daily | 15:00 | yesterday — see the note below | — |
| weekly | Friday 12:00 | last week | — |
| forex | every `forex.every_minutes`, Mon-Sat | the previous candle | — |

A tick on a holiday finds no bar for the current period and is recorded as
`no_new_data`. It does **not** scan the last session and present it as today's.

### Two hourly ticks, doing different jobs

Hourly candles are stamped with the START of their period and close at **:15**.
The board is scanned twice per candle, and the pair is deliberate:

| tick | forming bar | preview? | closed scanners judge |
|---|---|---|---|
| **:10** | 92% complete | **yes** — the heads-up | the bar that closed at :15 of the *previous* hour, 55 min old |
| **:18** | 5% complete | no, refused | **the bar that just closed**, 3 min old |

The `:10` tick exists for the preview and nothing else. Five minutes before a
close, the newest *completed* candle is 55 minutes old — so without a
forming-bar scanner, firing early buys nothing at all. That is exactly what
happened for one day when the `*_atc` scanners were removed and the schedule
was left behind them; the run log shows it plainly:

```
12-22  12:10  about_to_close: "11:15 (forming)"   ← the preview
              closed:         "10:15 (closed)"
12-23  11:10  closed:         "09:15 (closed)"    ← preview gone, 55 min stale
```

The `:18` tick is three minutes after the close because that is when the data
is there. Measured on 2026-12-23: at **12:16:10** only 483 of 497 symbols had
the candle that closed at 12:15; by **12:18:06**, 496 of 497. Firing at :16
would scan a partial universe.

**The hazard the pair creates, and the guard for it.** At `:18` a forming bar
also exists — the next candle, three minutes old. Previewing that is
previewing noise. `scan.forming_min_progress` (0.75) is how far through its
period a forming bar must be before an `ABOUT_TO_CLOSE` scanner will read it;
`session.choose` returns no bar below it, which yields no view, which yields
an empty panel rather than a wrong one. Verified end to end on live data:

```
13:10  bars {about_to_close: 12:15 (forming), closed: 11:15 (closed)}
       h_bull_full 8   h_bull_full_atc 8    h_bear_full_atc 30
13:18  bars {closed: 12:15 (closed)}
       h_bull_full 12  h_bull_full_atc 0    h_bear_full_atc 0
```

**A preview is not a signal.** The condition can still be false by the close —
that is what "about to" means. Measured against the confirming tick on
2026-12-23: of the names previewed at 12:10, **41 of 41** held; at 13:10,
**29 of 38**. It also cannot see a name that crosses in the final five minutes
(13 and 31 of them, those two hours). The UI keeps the two apart with the
amber **FORMING BAR** pill on the panel and `(forming)` on every row, and
`session.choose` will not substitute one kind of bar for the other.

Only `h_bull_full` / `h_bear_full` have previews. A twin for every hourly
scanner would roughly double a board that was just deliberately cut back;
`test_exactly_two_scanners_read_a_forming_bar` pins the count so a third is a
decision rather than a drift.

### The daily tick is known to be mistimed

`15:00`, against a 15:30 close. Every daily scanner is closed-mode and there
is no daily preview twin, so this tick judges **yesterday** — the run on
2026-12-22 at 15:00 reported `"2026-12-21 (closed)"`. Moving it to `15:33`
would judge the day that just closed. Left alone because it has not been
asked for, not because it is right.

The forex board fires on an interval cadence rather than clock times, because it
has no session to fire relative to. `mon-sat` because the forex week runs to
17:00 New York on Friday, which is 03:30 Saturday in IST; a Saturday tick after
that finds no new bars and records `no_new_data`.

### A gap behind today is warned about, not hidden

Found on the real cache on 18 Dec: `1d/` was current through the 17th while
`60m/` had stopped on the **15th**. Every hourly average therefore jumped two
sessions — the arithmetic stayed correct and the window silently was not the one
a chart would show. Worse, the run reported `ok`, because the live overlay
supplied a bar for today and hid the hole behind it.

`runner.settled_gap` now reads the cache **directly**, bypassing the overlay, and
a board built over a gap carries a warning through the API into the UI banner:

```
⚠ settled 60m history ends 2026-12-15, 2 trading day(s) behind
  - averages span a gap. Run the EOD fetch.
```

It is a warning rather than a refusal: the board is still the best available
answer, it just must not be read as though the history were complete.

#### The same check was wrong for weekly and monthly

Building the weekly board turned up a bug in the gap check itself. It measured
staleness by counting **weekdays** from the newest bar's stamp, and derived bars
are stamped at the **start** of their period. So on 18 Dec it reported:

```
1wk  newest 2026-12-14  ->  3 trading day(s) behind     # a current bar
1mo  newest 2026-12-01  -> 12 trading day(s) behind     # also current
```

Both perfectly up to date. Left alone, every weekly tick would have carried a
false "averages span a gap" banner on any day but Monday.

This is the same error already fixed in `session.covers()` — which compares ISO
week and year-month rather than dates for exactly this reason — and not fixed in
`settled_gap` alongside it. The existing weekly test only asserted the status
was not `no_new_data`, never that the run was warning-free, which is why it
passed through.

The fix is not to count periods instead of weekdays. Weekly and monthly bars do
not come from the provider at all — they are resampled from the daily series, so
the only thing that can make a weekly bar stale is a stale **daily** bar.
`GAP_BASIS` redirects the question to the series that actually answers it, and
the warning names it: *"settled 1d (which 1wk derives from) history ends …"*. A
test asserts a genuinely stale daily series still surfaces on the weekly board,
so the redirection cannot silence the warning it exists to raise.

#### Why 60m fell behind, and who owns it now

It had no scheduled owner. `daily.sh` fetched `1d` and `1wk`; `60m` was
refreshed only as a *side effect* of running `cpr.py swing`, which calls CPR's
`maybe_refresh`. On days nobody ran a swing scan, it simply stopped.

Now it has two owners, deliberately overlapping:

| who | when | covers |
|---|---|---|
| `settle.py`, in this app | 16:15 on trading days | days the app is running |
| `LLReclaim/scripts/daily.sh` | your cron, after the close | days it is not |

Settling is idempotent — `merge` never evicts and new wins on overlap — so both
running is harmless, and either alone is sufficient.

## The forming-bar guard in the shared cache

Closing the gap exposed a second, larger problem. `maybe_refresh` has **no
time-of-day check**, and there was **no completeness guard anywhere** in the
fetch → merge path. So running `cpr.py swing` during market hours with a stale
cache would fetch intraday and write the forming candle into
`LLReclaim/data/bars/`, read by every scanner and backtest in four projects.
Nothing raised. You had been safe only by always running these after the close.

`cache.merge` now refuses bars whose period has not closed, for every caller:

```
RELIANCE 60m: held back 1 forming bar(s) (2026-12-18 14:15) - not yet closed
60m: 1/1 symbols, +19 new bars      # was +20
```

Verified live by running the settle at **14:24, mid-session**, on the full F&O
universe:

- `60m` advanced to 18 Dec and stopped at the **13:15** bar (which ended 14:15)
- the **14:15 bar was refused**
- `1d` wrote **nothing** for today, because the day does not close until 15:30

One fetch, one instant, two intervals, two different correct answers.

And the proof it mattered: RELIANCE's 12:15 bar read **894,595** volume when
probed forming at 13:13 and settled at **945,660** — writing the forming value
would have stored a volume 5% wrong and a close ₹1.30 out.

Only the **tail** is trimmed. An incomplete bar in the middle of a series is a
provider fault, not a forming candle, and dropping interior rows would punch a
hole in history that looks exactly like a missing session. An interval the module
cannot measure is treated as complete and written: a silent data outage is worse
than the hazard the guard exists for.

### The one place the two layers disagree, on purpose

`llreclaim.bars.bar_end` returns `None` for an interval it does not model.
`app.session.bar_end` raises instead. Both are right:

- the **writer** treats it as complete and writes it — refusing would be a
  silent data outage;
- a **scanner** asking about an unmodelled interval is a configuration error,
  and guessing either answer would put a name on a watchlist for a reason nobody
  can check.

The arithmetic is shared; only the failure policy differs, and
`test_session.py` asserts the two never diverge on an interval they both model.
Staleness is judged per period, not by date — weekly bars are stamped with the
Monday of their week, so a date comparison would call every Tuesday-to-Friday
weekly scan stale.

Holidays are deliberately not in a list: a holiday is indistinguishable from a
day the provider served nothing, both deserve the same answer, and a hard-coded
calendar is wrong the first year nobody updates it.

## Running it

```bash
cd ScannerApp/backend
pip install -r requirements.txt
uvicorn app.main:app --reload            # API on :8000, scheduler starts with it

cd ../frontend
npm install
npm run dev                              # UI on :5173, /api proxied to :8000
```

The scheduler runs inside the API process: one process means one bar cache and
one lock, which is what stops a manual `POST /api/scans/run` and a scheduled
tick from fetching the same symbols twice.

### API

```
GET  /api/scanners                        the registry
GET  /api/scans/latest?timeframe=hourly   latest board, grouped by scanner
GET  /api/scans/history?symbol=NMDC       every appearance of one name (unused by the UI)
GET  /api/scans/runs?timeframe=hourly     recent ticks
GET  /api/health                          cache freshness, last run per timeframe
POST /api/scans/run?timeframe=hourly      fire now (&fetch_live=false to skip the fetch)
```

`/api/scans/latest` reports `checked` (the newest tick, whatever came of it) and
`showing` (the run the rows belong to) separately, with `stale` set when they
differ. The UI says "the newest tick found no data; these rows are from 10:10"
rather than presenting an older board under the current time.

`/api/scans/history` is kept and tested but no longer called from the front end.
It used to drive a per-symbol drawer that opened when a row was clicked; the
drawer was not worth the click, because by the time you want a symbol's history
you are looking at a chart. Rows are no longer clickable.

### The board is tabs, not columns

Four timeframe tabs, then **Bullish / Bearish** under them, each carrying its
total row count so the unchosen tab still says whether there is anything behind
it. Side by side the two directions competed for the same screen and neither
fitted — twelve panels of up to fifty rows. In practice you are looking for
longs or for shorts, not both at once, so the choice belongs in the navigation.

**The narrow CPR and squeeze panels sit under Bullish.** They are neither long
nor short — a narrow CPR is narrow whichever way you mean to trade it — and
briefly had a third tab of their own, which was asked to go. The constraint
that survives the move is that they are listed **once**: putting them under
both sides would double-count every name in them, which is the same reason
they are not mirrored per side in the registry.

In the code `Side` and `Tab` are now separate types, three values and two. A
panel is still labelled `neutral` by the API — that is true of the panel and
the frontend reads it to decide placement — it simply no longer has a tab named
after it. Keeping them one type is what would let the distinction quietly
collapse back.

### A row opens a chart, and the chart is the same arithmetic

Clicking a row expands the candles beneath it, drawn from `/api/chart`.

**The point is that it is not a second opinion.** The row says a name is 4.29%
past its SMA20; the chart has to show *that* SMA20, or the picture argues with
the number beside it. So the endpoint computes with the same functions the
board does — `levels.rolling_sma` and `levels.level_series` — and
`test_chart.py` asserts the agreement bar for bar rather than taking it on
trust. Verified live: of the hourly rows whose barrier is an average, 19 of 19
matched the chart's value at the row's own bar, exactly.

The panel widens to the full grid while a chart is open, and only one row is
open at a time.

#### `level_series`: the same rule, one pass instead of N

Asking `cprs_in_force` per bar is unusable — `last_completed` rebuilds a
filtered copy of the whole source series on every call, so the per-bar form is
quadratic in history length:

| 300-bar daily window, one symbol | |
|---|---|
| per-bar `cprs_in_force` | **10,283 ms** |
| `levels.level_series` | **38 ms** |

A whole chart payload is 38–52 ms per symbol, so it needs no caching layer.

Two things cost real debugging and are now pinned by tests:

- **Period keys, not raw session dates.** The first merge walk compared
  `src.session < bar.session` and disagreed with `cprs_in_force` on **112 of
  120** hourly cases — weekly and monthly bars carry the period's start date,
  so the comparison is wrong at every boundary. The corrected version was
  checked over 25 symbols on three boards: **59,658 comparisons, zero
  differences.**
- **The chart must read what the RUNNER reads, not the settled cache.** Found
  by looking at the screenshot: the row said SUNPHARMA was judged on
  2026-12-23 10:15 and the chart ended at 2026-12-22 15:15 — a full session
  behind, because the settled cache does not carry today and `runner` overlays
  the live store on top of it. `Service.chart` now builds the same
  `TickReader`, without fetching: the tick already wrote the live store, so
  opening a chart costs no network. The test that failed on this now builds
  its expected view the same way; against the raw cache on both sides it would
  have passed while the UI was quietly stale.

It also ends where the board ends. Every scanner is `CLOSED` mode, so the
chart cuts at the last *completed* candle via the same `session.choose` the
runner uses. Drawing the forming one past it would put a candle on the chart
that nothing has judged — and invite reading a level cross that has not
happened.

#### One CPR per board — chosen by the board, not by the scanner

| Board | Band drawn |
|---|---|
| hourly | weekly CPR |
| daily | monthly CPR |
| weekly | monthly CPR |
| forex | weekly CPR — its bars are hourly (`forex.every_minutes`, default 60) |

The next period up from the bars you are looking at, fixed per board so the
same band is in the same place on every chart of that board. Plus all three
SMAs, always.

This replaced an earlier rule — *draw exactly the CPRs that scanner tested* —
and the trade is worth stating, because it cuts both ways:

- **A chart can show a band its scanner never tested.** A Dow or swing-break
  panel tests no CPR at all and still gets the board's band, as a frame of
  reference rather than as a reason.
- **A chart can hide a band its scanner did test.** The hourly full-stack
  scanner judges the daily, weekly *and* monthly CPR; only the weekly is
  drawn. Where the binding level was one of the hidden ones the barrier line
  still carries it, labelled — a dashed line reading "daily TC" with no daily
  band around it. The number is there; the band is not.

Three bands at nine lines was the reason to change. On an hourly chart the
daily band steps every session and sits directly on the candles — accurate
and unreadable at the same time.

#### A white chart inside a dark app

Deliberate, and the reason the chart's palette is validated against `#ffffff`
rather than against `--panel`. Candles plus up to twelve overlaid level lines
is the one place here where ink-on-paper beats the dark surface. `.chart`
carries its own local text, border and error tokens; nothing outside it
inherits them, because the app's `--warn` amber and `--short` red were stepped
for `#0f1115` and are unreadable on white.

#### The hues were specified; the steps were computed

Green / red / black for the 20 / 50 / 200 SMA and yellow / purple for the
weekly / monthly CPR were asked for. What the `dataviz` validator decided is
the exact step of each against `#ffffff`, and the two slots nobody named:

- **The daily CPR is blue `#1f6fd0`** — the one CPR timeframe left open, and
  the remaining hue that clears the other five.
- **The candles are lightened** to `#5cb98a` / `#ea8b93`. They have to be:
  SMA20 is green and SMA50 is red, so saturated candles would repeat two of
  the line hues. At these steps every line↔candle pair is ≥ 21 ΔE in normal
  vision, which is what lets a line stay readable across a body.
- **The yellow is `#bd8a00`, not a bright yellow.** Anything lighter fails
  contrast against white: `#c79100` measured 2.81:1, under the 3:1 floor.

Two checks still **FAIL**, both knowingly, both with a secondary encoding in
place of the colour:

| Pair | ΔE | Why it stands | Secondary encoding |
|---|---|---|---|
| candle up ↔ down | 3.1 deutan | the universal candle problem | up candles are hollow |
| SMA20 ↔ SMA50 | 5.8 deutan | green-vs-red *is* the request | line width 1 / 2 / 3, legend, axis labels |

Black fails the chroma floor by construction — it is achromatic, so the check
does not apply, and on white it is the most separable ink there is.

Inside one CPR, colour already carries the timeframe, so **dash carries the
edge**: TC and BC solid, the pivot dashed between them. Only TC takes a
price-axis label, and its `title` is cleared on the other two rather than just
`lastValueVisible` — a titled series labels the axis either way. With all nine
titled the axis showed nine CPR tags and buried the SMAs and the barrier,
which are the numbers the row is actually about.

### The Trade button deep-links — the first reading of this was wrong

It now opens `…/terminal?symbol=<TICKER>&interval=<code>`, landing on the same
name and the same timeframe as the row.

For one commit it did not, and the reason is worth keeping. The conclusion
"there is no deep-link" came from switching instruments in the terminal and
watching the address bar never change. **That tested the wrong direction.**
tradingcharts does not *write* the symbol into the URL as you click around,
but it does *read* one on load: its bundle parses `?symbol=`, and where the
value is a plain ticker rather than its internal `EXCH:SEG:ID:TICKER` form it
resolves the ticker against the datafeed's own symbol search. Checked against
the live site, not just the bundle — `?symbol=RELIANCE&interval=60` loads
"RELIANCE · 60 · NSE".

Embedding it in an iframe *is* possible — it sends `frame-ancestors *` and no
`X-Frame-Options`. Still not done: framing a live trading session on
`localhost` risks the login breaking on third-party-cookie partitioning, and
with the deep-link working a new tab costs nothing.

Everything the button needs comes from `/api/terminal`, so another broker is a
`settings.yaml` edit:

```yaml
terminal:
  url: "https://tradingcharts.co/terminal"
  symbol_param: "symbol"
  interval_param: "interval"
  intervals: {hourly: "60", daily: "1D", weekly: "1W"}
```

`intervals` maps *our* board ids to that terminal's codes. No `forex` entry:
this terminal is Indian cash equity through Dhan and a currency pair would not
resolve, so that board deep-links nothing and the button opens the bare URL.
A board missing from the map is a silent downgrade — the symbol still carries,
only the timeframe falls back — which is why `test_api.py` asserts the three
equity boards each have one. Clear `symbol_param` and the old behaviour
returns: open the URL, copy the symbol to the clipboard, and say so.

## Verification

```bash
cd ScannerApp/backend
python3 -m pytest -q                 # 429, no network, frozen clock
python3 -m pytest -m parity -q       # 15, against the real cache (~1m45)

cd ../frontend && npm run build      # typecheck + bundle

# touched by this work: the forming-bar guard in bars.py + cache.py
cd ../../CPR         && python3 -m pytest tests/ backtest/tests/ -q   # 134 (+27 cache names)
cd ../DowBreakout    && python3 -m pytest tests/ -q                   # 69 (+10 the short mirror)
cd ../LLReclaim      && python3 -m pytest tests/ -q                   # 541 (+28 forming-bar guard, +10 markets)
```

### What the tests actually assert

The ones that matter are negative:

- **A `CLOSED` scanner never sees the forming bar** — fed a forming candle whose
  values *would* qualify, and asserted absent.
- **A fetch does not touch the shared cache** — `LLReclaim/data/` fingerprinted
  before and after.
- **A holiday tick records `no_new_data`** and emits no hits; a weekend tick
  does not even read.
- **Bars are read once per tick** no matter how many scanners ask.
- **Every row names the candle it came from**, in the API and in the UI.
- **A gap in the settled history is warned about**, measured against the cache
  directly so the live overlay cannot hide it.

### Parity with the CLI

`-m parity` checks this app against `cpr.py swing`, which has been read against
charts for months. It is a **containment** check, not equality, because the
scanners are deliberately not the same:

```
h_bull_full      above daily AND weekly AND monthly CPR + 20/50/200 SMA
CLI `full`       above weekly CPR + 20/50/200 SMA          -> app ⊆ CLI

h_bull_below200  above 20/50 SMA, below 200  (no CPR condition)
CLI `below_200`  above weekly CPR + 20/50, below 200       -> CLI ⊆ app
```

Measured as of 2026-12-15: app `h_bull_full` 44 names, all inside the CLI's 70;
CLI `below_200` 6 names, all inside the app's 9. Either containment breaking
means the two disagree about which bar is current — the failure this design
exists to prevent.

The comparison must be pinned to a **completed** session. Run intraday, the CLI
reads the newest bar in the cache whether or not it is from today, so at 14:00 it
reports yesterday's last hourly bar as today's board while this app reports
`no_new_data`. Both behave as designed; comparing them then measures nothing.

> When setting `fresh_sessions`, note that **negative** is the off switch — `0`
> is a real setting meaning "crossed today". The `SwingParams` comment said
> `0 = off`, which was wrong; corrected in this change.

## A symbol the reader cannot name

Found while checking whether the cache had enough daily history for a 200 SMA:
only 2 of 218 F&O symbols fell short — and both contained an ampersand.

| | |
|---|---|
| LLReclaim writes | `symbol.replace("/", "_").replace("&", "_AMP_")` → `M_AMP_M.parquet` |
| LLReclaim's listing reverses it | `.replace("_AMP_", "&")` ✓ |
| CPR's reader tried | `M&M`, `M_M` — **neither matches** |

So `cprscan` could not read any symbol containing `&`, and its comment named
M&M and GVT&D as the cases it handled. It handled neither. **M&M** — Mahindra &
Mahindra, a large liquid F&O name — and **GVT&D** read as empty from every
`cpr.py scan`, every `cpr.py swing` and every board this app produced, while
138 KB of `GVT_AMP_D.parquet` sat on disk unreachable by the name the universe
uses. Nothing raised: a symbol with no bars is dropped and the list comes back
one name shorter.

Fixed in `cprscan/cache.py`, which now also un-mangles `symbols()` — that used
to hand back `M_AMP_M`, a name matching no universe entry, so a symbol could be
listed and still unusable. Five `&` names were recovered across the cache
(ARE&M, GVT&D, J&KBANK, M&M, M&MFIN); the F&O scan went from 210 symbols to 218.

`tests/test_cache_names.py` pins the mangling against the literal filenames the
writer produces. The mangling is restated rather than imported because CPR
deliberately has no Python dependency on LLReclaim — `refresh.py` shells out to
`llr.py` for the same reason — and these tests are the price of that choice.

### And the general version of it

A dropped symbol is invisible by construction. So a run now reports how many it
could not read at all:

```
⚠ 6 of 218 symbols had no 60m bars and were not scanned
```

Those six (HYUNDAI, PREMIERENE, SAGILITY, SWIGGY, UJJIVANSFB, WAAREEENER) are
recent listings with no hourly history — they have daily bars and scan fine on
that board. That is a data-coverage fact rather than a bug, which is exactly why
it is a warning and not a failure. The point is that the *next* one of these is
visible instead of silent.

## What is built

**35 scanners** across four boards: fourteen hourly, ten daily, nine weekly
and two on forex — counting the Dow reversals, swing-high breakouts and LL CRC
lists that sit on those boards.

The three NSE boards scan the **union of the offered universes — 497 symbols**
— and the UI filters rows to All / F&O / Nifty 50 / 100 / 200 / 500 without
rescanning. See "Filtering by universe" below.

**The hourly board: fourteen scanners.**

| id | side | conditions |
|---|---|---|
| `h_bull_full` | long | above daily + weekly + monthly CPR, above 20/50/200 SMA |
| `h_bear_full` | short | the mirror |
| `h_bull_full_atc` | long | the same conditions on the candle still forming — the :10 preview |
| `h_bear_full_atc` | short | the mirror |
| `h_bull_below200` | long | above 20 + 50 SMA, below the 200 |
| `h_bear_above200` | short | below 20 + 50 SMA, above the 200 |
| `h_bull_above20_weekly` | long | above the 20 SMA and the **weekly CPR**, below 50 and 200 |
| `h_bear_below20_weekly` | short | the mirror |
| `h_narrow_weekly_cpr` | — | narrow weekly CPR: width ≤ 0.15% of close **and** a bottom-quintile weekly range |
| `h_squeeze` | — | weekly CPR edges + 20/50/200 SMA within 4%, price inside |
| `h_bull_dowbreak` / `h_bear_dowbreak` | both | Dow reversal off daily pivots |
| `h_bull_swingbreak` | long | the stack, plus a close through a confirmed swing high |
| `h_bull_llcrc` | long | LL CRC complete — closed back through the lower-low candle's high after retesting it |

**The daily board: ten**, with `d_` ids. The same full stack, the same
structural four, and **one** band rung rather than two — gated on the
**monthly** CPR, one timeframe above its own, where hourly's is gated on the
weekly:

| id | side | conditions |
|---|---|---|
| `d_bull_full` / `d_bear_full` | both | above/below daily + weekly + monthly CPR and 20/50/200 daily SMA |
| `d_bull_above20_monthly` | long | above the 20 SMA and the **monthly CPR**, below 50 and 200 |
| `d_bear_below20_monthly` | short | the mirror |
| `d_narrow_monthly_cpr` | — | narrow **monthly** CPR, by the same two-part rule |
| `d_squeeze` | — | monthly CPR edges + 20/50/200 daily SMA within 4%, price inside |
| `d_bull_dowbreak` / `d_bear_dowbreak` | both | Dow reversal off daily pivots |
| `d_bull_swingbreak` | long | the stack, plus a close through a confirmed swing high |
| `d_bull_llcrc` | long | LL CRC complete, on daily bars |

**And the weekly board: nine**, with `w_` ids — the band is split in two,
there is no narrow-CPR entry and no Dow entry, and the CPR stack is **weekly +
monthly only**:

| id | side | conditions |
|---|---|---|
| `w_bull_full` / `w_bear_full` | both | above/below **weekly + monthly** CPR and 20/50/200 weekly SMA — no daily CPR, see below |
| `w_bull_below50` / `w_bear_above50` | both | past the 20 weekly SMA, the 50 still ahead |
| `w_bull_below200` / `w_bear_above200` | both | past the 50 weekly SMA, the 200 still ahead |
| `w_squeeze` | — | monthly CPR edges + 20/50/200 weekly SMA within 4%, price inside |
| `w_bull_swingbreak` | long | the stack, plus a close through a confirmed swing high |
| `w_bull_llcrc` | long | LL CRC complete, on weekly bars |

#### The weekly board does not ask about the daily CPR

Every other board asks about all three CPRs. This one asks about the weekly and
the monthly, and the reason is a measurement rather than a preference.

**A daily CPR re-computes every session while this board's bar is a week.** It
is a fast level on a slow chart, and it flips far more often than anything else
in the stack — which wrecked the freshness gate. Of the 40 names `w_bull_full`
reported for the week of 14-Dec:

```
failed 1 of 6 conditions a week earlier :  16   <- 12 of these: the daily CPR ALONE
failed 2 of 6                           :  15
failed 3 of 6                           :   2
failed 4 of 6                           :   5
failed 5 of 6                           :   1
failed 6 of 6                           :   1
```

Those 12 had been above every other level a week earlier and had merely slipped
under a level that moves daily. The panel was calling that a fresh weekly
breakout. Across six weeks measured the daily CPR accounted for 2–12 names a
week — typically 15% of the panel, 30% in the worst week.

**After dropping it**, on the same bar:

| | before | after |
|---|---|---|
| standing above the stack | 75 | **90** |
| reported as fresh | 40 | **32** |
| already above a week ago (leaked) | 0 | **0** |
| of the fresh, price actually had to rise | 39 / 40 | **28 / 32** |

The standing count *rises* — one fewer condition admits names that previously
failed it — while the fresh count falls. Both halves of that are the point, and
it is why the honest figure is 32 rather than the 28 a naive subtraction gives.

What remains is defensible at this timeframe: 13 of the 32 now rest on the
weekly CPR alone, and a weekly CPR steps once per week, which is exactly this
board's own cadence. A name crossing it during the week of 14-Dec crossed it on
the timeframe the board reports.

Applied to **all three** weekly scanners that name a CPR, including
`w_bull_swingbreak`. One board carrying two definitions of "the stack" is how
the next discrepancy gets built. Three tests pin it: no weekly scanner names
the daily CPR, every weekly scanner that names a CPR names the same ones, and
the other boards still do name it — because hourly and daily bars are at or
faster than a daily CPR's cadence, where the condition is a fair one.

Nothing pinned the weekly CPR stack before this, which is why removing the
daily CPR broke no test. That gap is now closed.

There was a **second**, independent cause behind those same numbers, found
later and fixed rather than designed around — see below. The argument above
stands on its own: a level that steps daily is still the wrong cadence for a
board whose bar is a week, however correctly it is computed.

#### The daily CPR was derived from the candle it judged

Reported as "`d_bull_full` keeps listing KOTAKBANK, which has been above
everything since 25 August". It was right, and the cause was not the scanner.

`cprscan.indicator.last_completed` takes an `include_current_period` flag and
its docstring names the two questions it serves — *planning* ("which levels
govern the period after `as_of`?") and *positioning* ("which levels were in
force DURING `as_of`?"). **The DAILY branch short-circuited before it ever
read the flag:**

```python
if interval == DAILY:
    usable = [b for b in bars if b.session <= as_of]      # <= , not <
```

So the daily CPR in force on day D was computed from day D's own bar. The
consequence is algebraic — with `TC = (H + L + 4C)/6`,

```
close > TC   ⟺   6C > H + L + 4C   ⟺   C > (H + L)/2
```

"Closed above the daily CPR" was not a level test at all. It was *"the candle
closed in the upper half of its own range"* — a property of one candle's
**shape**. Measured identical on 12 of 12 sessions for KOTAKBANK and 60 of 60
F&O symbols.

**Why it surfaced as a freshness bug rather than a wrong level.** Candle shape
flips almost every session, so `fresh_sessions=0` dating saw a brand-new
crossing constantly. KOTAKBANK's `dTC` column over twelve sessions:

```
F T F T T F F T F T F F
```

Of the 14 names on `d_bull_full` for 2026-12-21, **6 were there only because
of this**. KOTAKBANK's real conditions had held for a long time — SMA200 since
**2026-08-24**, exactly the date reported; SMA50 since 09-30; monthly CPR and
SMA20 since 10-01. On 12-21 the only condition one session old was the weekly
TC.

The fix is to honour the flag the docstring already promised. On that session
KOTAKBANK closed at **522.00** against a daily TC of **522.25** — 12-18's
candle, as a CPR should be — so it correctly did not qualify. The old code
compared it to 521.76, its *own* candle's TC, which a 522.00 close clears by
construction.

| `d_bull_full`, session 2026-12-21 | before | after |
|---|---|---|
| names reported | 14 | **18** |
| KOTAKBANK listed | yes | **no** |

The count *rises* for the same reason it did on the weekly board: a condition
that was false on candle shape alone was also excluding names that deserved to
be there.

**It was worse on the hourly board, in a different way.** There the daily bar
is still *forming* intraday, so the level came from an unfinished candle.
RELIANCE, hourly bar of 2026-12-22: the daily TC in force is now **1238.40**,
from the 12-21 session, where it used to be **1232.78** — the very session
being traded.

**The backtest had it right all along, and nothing compared them.**
`stack_backtest.daily_levels_by_session` states the rule outright — *"a bar
closes at the end of its own session, so it governs the NEXT one"* — and its
docstring claimed to mirror `last_completed(..., include_current_period=False)`.
It did not, because that function did not do what its own docstring said. So
the live board and the backtest justifying it disagreed about every session.
They now agree on **360 of 360** real sessions across six symbols, and
`test_the_daily_cpr_agrees_with_the_backtest_twin` pins it — verified to fail
against the unfixed code, which the first version of that test did not, because
its fixture gave every bar the same CPR.

Because the function is shared, the fix also corrected CPR's own swing
scanners, which pass the same flag. Six tests moved with
it — `level_series`'s merge walk had deliberately mirrored the old rule, and
the `range_ranks` fixtures stood a session too late. One test was inverted
outright: it used to assert the defect so it could not change silently, and
now asserts the direction so it cannot come back.

#### What used to be here, and why it is not

Three readings were listed on every board and have been removed on request:

| removed | what it asked |
|---|---|
| `*_full_atc` | the full stack read off the **forming** candle — "about to close above everything". **The hourly pair has since been restored**: removing it left the `:10` tick with no job and every hourly result 55 minutes stale. See *Two hourly ticks*. The daily and weekly ones stayed removed. |
| `*_undermonth` / `*_overmonth` | above daily + weekly CPR and all SMAs, **short of** the monthly |
| `*_llcrc_armed`, `*_llcrc_full`, `*_llcrc_full_armed` | the retest awaiting its close, and the two stack-gated reclaim variants |

The daily board also lost its `below200` band rung, and gained
`d_bull_above20_monthly` in its place.

**The engine still carries all three capabilities** — `Mode.ABOUT_TO_CLOSE`,
`short_of_cprs` and `llcrc.ARMED` — and each is still covered by tests that
build their own scanner rather than looking one up by id. Each is one tuple
away from being back on a board, and `short_of_cprs` in particular encodes a
distinction that cost a measured bug to get right (below). Deleting the
mechanism to match the request would throw that away to save nothing.

**Narrow CPR and squeeze are direction-free** — a narrow
range is narrow and a cluster is tight whichever way you mean to trade it — so
they appear once rather than mirrored per side. The requested list has "tight
picture" under both bullish and bearish; listing it twice would report the same
names twice and make the counts lie. `swing.py` already says so and computes the
squeeze once. A test asserts no structural scanner is ever duplicated.

### The band is rungs, and that is why the SMA sets are split

A band scanner says which side of *each* average price must sit on, and the
boards ask for different numbers of rungs:

| board | rungs per side |
|---|---|
| hourly | **above 20, below 50 and 200** (gated on the weekly CPR), and **above 20 and 50, below 200** |
| daily | **above 20, below 50 and 200** (gated on the monthly CPR) |
| weekly | **above 20, below 50**, and **above 50, below 200** |

On a weekly chart a stock takes months to cross an average, so those are two
distinct stages of the same recovery rather than one list. The counts differ
because the request differed; the test writes them out rather than deriving one
board from another.

This is the reason `above_smas` and `below_smas` are separate sets rather than
one ordered `smas=(20, 50, 200)` tuple. A single tuple cannot say which side of
each average price must sit on, so these rows would have been silently
unrepresentable — the registry was built this way from the start specifically to
hold them. A test asserts the two rungs can never both fire for one name, on either board
that has two, since `below 50` and `above 50` contradict — a second rung is the
only way to double-count one symbol.

### The same three numbers mean different things per board

```
200 hourly bars  ~ 28 sessions
200 daily bars   ~ 1 trading year
200 weekly bars  ~ 4 years
```

They are different filters wearing the same name, and quoting one while the
reader looks at the other is how a name reaches a list with its close below the
average the reader can see. `levels.build` already computed averages on the
timeframe's own bars, so nothing needed generalising — but the *interpretation*
did, which is why every daily label says "daily SMA".

Checked before building the daily board: only 2 of 218 F&O symbols had fewer
than 200 daily bars, and both turned out to be the `&` naming bug rather than
thin history.

**Weekly is the first board where the depth is genuinely unavailable.** 208 of
218 have the 200 weekly bars; the other ten are recent listings — SWIGGY,
HYUNDAI, JIOFIN, ATHERENERG and six more — that have 79 to 189 weeks of history
and no 200-week average at all.

`rolling_sma` returns `None` rather than a short-window average, so those names
simply never appear on a list needing the 200. That refusal is right: treating a
missing average as cleared would run the young end of the universe under a
different rule from the rest. It is also **invisible** — a name absent because
it was ruled ineligible looks exactly like a name absent because it was tested
and found wanting, which is the same shape of silence that hid M&M. So the run
says so:

```
10 symbols are too young for the full 200-bar average and cannot appear
on lists needing it: ATHERENERG, ENRIN, HYUNDAI, JIOFIN, MANKIND and 5 more
```

They stay eligible for the fast rung, which does not ask for the 200. Refusing
them everywhere would hide live setups along with the unknowable ones.

### The forming weekly bar is derived, not fetched

`BarCache.read` answers `1wk` by resampling the daily series rather than opening
a `1wk/` folder, because a period series fetched directly disagrees with one
built from the days inside it. That reasoning does not stop at the settled
history.

The Friday noon scan fires 3.5 hours before the weekly candle closes, so the
whole point of it is a weekly bar containing today — and today's daily bar is in
the quarantined live store, not the settled cache. Asking the provider for a
forming `1wk` bar would have been the easy route and would have reintroduced
precisely the second construction the derived cache exists to avoid, differing
from the settled bars on the one candle every scan turns on.

So `TickReader` resamples derived intervals from **its own** daily series, the
one with today already overlaid. `NEEDS[WEEKLY]` is therefore `(1d,)` and no
weekly fetch happens at all. The recursion lands in the memoised daily read, so
asking for weekly, monthly and daily in one tick still costs **one** pass over
the parquet — which matters, because reading bars is almost all of a scan's 26
seconds. Two tests pin it: a decoy `1wk` entry at 999 that no correct reader
returns, and a live daily bar at 150 that must reach the week's close and high.

### A narrow CPR is not a narrow period, and that was a real defect

**Reported from the UI: the panel was listing stocks whose CPR was wide.** It
was not — every name on it had TC, BC and pivot near-identical, which is exactly
what a narrow CPR means. The arithmetic was right. What was wrong was what the
condition *selects*:

```
P  = (H + L + C)/3        BC = (H + L)/2        TC = 2P − BC
TC − BC = |2C − H − L| / 3 = (2/3) × |close − range midpoint|
```

**A CPR pinches to a point whenever the close finishes mid-range — however wide
the period was.** BOSCHLTD's week of 14 Dec spanned 3.28% and its three CPR
levels came out identical to the paisa, because 2 × 57950 is exactly
58900 + 57000. ANGELONE's week spanned 6.64% against a 6.43% weekly median and
its CPR measured 200× narrower than median, purely because the close landed
0.019% from the midpoint.

So the **narrow CPR** panel was listing midpoint-closes, not consolidation.
`CPR/cprscan/indicator.py:36` states the same identity, and its CLI prints the
measurement behind it: over 47,892 Nifty 500 stock-days, next-period trendiness
is flat (~0.44) across every width quintile and the next move is *smaller* after
a narrow CPR — "it selects calm stocks, not coiled ones."

#### The fix: both conditions, and the second is a rank

The period's own range must also sit in the **bottom quintile of its last
twenty** (`NARROW_RANGE_RANK = 0.20`, `levels.range_ranks`). A rank and not a
percentage, because "narrow" has no absolute meaning across intervals — the
median range is **2.77% daily, 6.43% weekly, 14.42% monthly**, and the flat
0.15% width cut caught 17.5% of daily CPRs but only 3.4% of monthly ones. Ranked
against the symbol's own recent periods it is scale-free in both directions. A
symbol with under twenty completed periods is absent from the result and the
scanner refuses, the same rule a missing average gets.

Measured at one instant across 497 symbols:

| panel | before | after |
|---|---|---|
| `h_narrow_weekly_cpr` | 45 | **16** |
| `d_narrow_monthly_cpr` | 13 | **3** |

Hand-checked at the boundary:

| symbol | verdict | week range | rank | CPR width |
|---|---|---|---|---|
| CESC | kept | 2.29% | 0.00 | 0.0588% |
| LENSKART | kept | 3.27% | 0.05 | 0.0070% |
| PAGEIND | dropped | 3.69% | 0.21 | 0.0424% |
| ANGELONE | dropped | 6.64% | 0.37 | 0.0731% |
| TCS | dropped | 7.08% | 0.68 | 0.0667% |

CESC was the narrowest week of its last twenty; TCS's CPR was hairline on a 7%
week. PAGEIND at 0.21 is one step the wrong side of the cut, which is what a
quintile boundary looks like.

#### Cost, and why only one interval is ranked

Ranking walks twenty periods per symbol per interval.
`registry.ranked_intervals` returns only the interval a scanner on that board
actually names — weekly on the hourly board, monthly on the daily, **nothing on
the weekly board**, which has no narrow-CPR scanner at all. Ranking all three
everywhere cost the weekly board 1.4s for a number nobody read. The
prior-session view is not ranked either: freshness re-tests price-vs-level
conditions only, and a narrow-CPR scanner is structural so it is never dated.
Net **+0.6s hourly, +0.5s daily, zero weekly**.

The squeeze scanners are left alone. They measure the spread across the CPR
edges *and* the averages and require price inside the band, so the CPR's width is
one term of five rather than the whole condition.

### Narrow CPR is listed once per interval, not once per board

A CPR's width and its period's range rank are both properties of the period that
produced it, and have nothing to do with which bars you compare against them — so
an hourly and a daily scanner on the same interval would return byte-identical
lists under two names. The requested
list pairs them the same way: narrow **weekly** on the hourly board, narrow
**monthly** on the daily.

That pairing is also why the **weekly board has no narrow-CPR scanner**. Both
CPRs worth pairing are already spoken for, and a third entry would be one of the
existing two lists under a new heading.

The squeeze is different and genuinely belongs on all three: its averages come
from the timeframe's own bars and price must sit inside the band, so the lists do
not coincide. The hourly one measures the weekly CPR, keeping it identical to
`swing.py` so the parity test means something; the daily and weekly ones both
measure the monthly — the only CPR above weekly — but against averages of ~10
months and ~4 years respectively, so they select different stocks from the same
level. A test asserts exactly one squeeze per board.

### Two condition kinds beyond price-vs-level

`narrow_cpr` and `squeeze_cpr` ask about the **levels themselves** rather than
where price sits relative to them, so they are checked separately and cannot
produce a barrier. They report the measurement instead — and because
`distance_pct` then means three different things, `metric_name` travels with it:

```
clear by  % past the binding level   smallest = just crossed, stop still close
width     TC to BC, % of close       smallest = closed nearest its midpoint
spread    the level cluster's span   smallest = most compressed
room to   a level still ahead        smallest = nearest target
```

One ascending sort serves all four, because smallest is most interesting in
every case — but they are not the same quantity, so the UI takes its column
header from the data rather than assuming "clear by".

### "Short of" is not "below"

The bug this caught. "Closed **below** the monthly CPR" means below its *bottom*
edge — below the whole range. "**Short of** the monthly CPR" means it has not
cleared the *top* edge, so anywhere beneath that counts, including inside the
range. `swing.py` writes the second as `not side.beyond(close, tc)`, which also
makes equality count: a close sitting exactly on the monthly TC has not cleared
it.

Coding the second as the first emptied the list. Measured at 13:15 on 18-Dec:
**0 long names and 3 short**, against **5 and 7** once corrected. An empty list
looks exactly like a quiet market, which is why a parity test now asserts both
sides are never simultaneously empty.

So `Test` has four forms — `ABOVE`, `BELOW` and the two `NOT_` negations that
allow equality — and only the strict ones can be named the barrier. A level
price has merely not reached was never cleared, and reporting it as the binding
barrier would present an unpassed level as passed.

Daily CPR needed no new code, incidentally: `period_key(day, "1d")` already
returns the day and `period_is_over` already calls a past day finished. It had
simply never been wired up, because `swing.py` works in weekly and monthly only.

### Dow reversals: the one condition that is neither a CPR nor an average

Four more — `h_bull_dowbreak`, `h_bear_dowbreak` and the daily pair — bringing
the total to **35**. The level is the most recent *confirmed* swing pivot while
the daily structure holds: a swing high under a downtrend for the breakout, a
swing low under an uptrend for the breakdown. It comes from
`dowbreak.structure`, which was long-only and is now mirrored.

On the **hourly** board the daily-structure/hourly-entry pairing is the whole
point, and the one-session shift is what makes it honest: `armed_levels` already
maps each session to the level knowable at the *previous* close, so a 10:15
scanner trades a level that existed at yesterday's 15:30 and never one that
needed today to confirm. A test asserts that through the app, by comparing the
view's level against one computed from a daily series with today's bar removed
entirely.

There is **no weekly Dow scanner**. The armed level comes from daily pivots, so
a weekly entry would compare a weekly close against daily structure and report
the same handful of names for days under a heading implying weekly structure.
Weekly pivots would be a different indicator, not a third board.

#### The break has to be new

`broken_by(close)` alone lists every name that has ever taken its level and kept
going. Measured on 17 Dec: **five** F&O names sat through their short triggers —
AMBUJACEM 9% through, GODFRYPHLP 4% through — and exactly **one**, BSE, had
crossed on that bar, from 4038.0 to 3953.0 against a 3965.9 trigger. Without the
freshness rule the list is "stocks in a trend", which is the same inflation
`structure.py`'s disarm rule exists to stop, in list form.

So the previous bar of the timeframe must still have been on the other side of
the same level. **No tunable window is needed**, because the schedule reads every
completed candle exactly once — the 10:15 hourly bar is read by the 11:10 tick
and by no other — so a break is reported once, on the tick that first sees it,
and earlier ones stay in the persisted run history instead of padding the board.

#### A Dow list can be empty for two different reasons

Dow levels are keyed by session. An hourly board reading today while the daily
series stops at yesterday has nothing armed for the session it is scanning, so
every Dow list comes back empty — indistinguishable from "nothing broke out".
Hit exactly that running the real hourly board on 18 Dec against a daily cache
settled through the 17th: both lists read 0 for a reason that had nothing to do
with the market. It now says so, and the warning disappears once the live
overlay supplies today's daily bar.

Verified on the live board at 16:49 on 18 Dec: **7 long and 34 short levels
armed**, 6 short triggers currently broken, none of them crossed between the
14:15 and 15:15 hourly closes — so an empty board, correctly, and demonstrably
not a broken one.

#### What it costs

`armed_levels` walks the pivot detector over the full daily history, so each
side is its own pass over ~3,600 bars per symbol. Computed **once per symbol**
rather than once per mode — building it inside `levels.build` meant four walks
where two do. The hourly board takes ~25s against the settled cache and 32s with
a live fetch, well inside the five minutes between 10:10 and the 10:15 close.
(Only the tail of the daily series can matter to a recent pivot, so a ~250-bar
window would cut this considerably; at 25s it is not worth the proof.)

#### These are watchlists, not signals

Only the long side is backtested, and only as a complete strategy with stops and
sizing — `DowBreakout/README.md`: +0.514 R in the first half of the data, +0.008
in the second, needing a wide stop. The short side is a structural mirror with no
measurement behind it at all.

### The swing-high breakout: the same candle does all three things

Three — `h_bull_swingbreak`, `d_bull_swingbreak`, `w_bull_swingbreak`. One
shape, one per NSE board:

> price closes above all three CPRs and all three SMAs, has made a swing high,
> and takes that swing high out with a **marubozu**.

**Long only.** Every other directional scanner is mirrored per side; this one
is not, because only the long side was asked for and a bearish mirror would be
a list nobody requested with nothing behind it. `test_the_sides_balance_except_
where_they_are_meant_not_to` asserts the asymmetry rather than tolerating it.

#### The swing high is on the board's own timeframe

Unlike the Dow scanners, which read **daily** structure whatever board they sit
on. The request was about the same candles clearing the stack, forming the
pivot and breaking it, so hourly means hourly pivots.

That rules out reusing `dowbreak.armed_levels(require_trend=False)`, which
computes very nearly this level — its own docstring says that without the trend
requirement "the setup degrades to 'break the last swing high'". It is keyed by
**session** and shifted a session, which is right for daily structure driving
an hourly entry and wrong here: every hourly bar of a day would collapse onto
one key. `levels.confirmed_swing_highs` is keyed by bar timestamp instead.

The practical consequence is largest on the weekly board. A strength-3 weekly
pivot is confirmed three *weeks* after it forms, so the level being broken is a
month old by construction. That is not a defect — a pivot nobody could see yet
is not a level anybody was watching — but it is why the weekly list is nearly
always empty.

#### Three conditions, split by what kind of thing they are

The **level** is just one more thing price must be above, so `_required` adds
it as an ordinary `Test.ABOVE` condition and `evaluate`'s existing
`max(exceeded)` picks it up. When the swing high is the hardest level the
candle cleared, the board's "clear by" column becomes *how far past the swing
high this candle closed* — the number the list exists to show, obtained with no
new arithmetic. On the daily board the previous session's CPR TC often binds
instead, which is correct: on a name that has been rallying, yesterday's pivot
sits above a swing high confirmed three sessions ago.

The other two are properties of a **bar**, not of a level, and are checked in
`_swing_break_ok` after the level tests pass:

- **The break has to be new** — the previous bar must still have been under the
  *same* swing high. Without it a name that broke out in November and trended
  all December would sit on the list every day. Identical to the Dow rule, and
  it needs no freshness window for the same reason: the schedule reads each
  completed candle exactly once.
- **The candle has to have a body** — bullish, and at least 70% of the bar's
  range. A zero-range bar (real data contains them on frozen sessions) refuses
  rather than scoring a perfect 1.0.

#### Cost

A pivot walk per symbol, computed **once per symbol** rather than once per mode
and gated on some scanner actually asking — `registry.swing_strength_for`
returns None for a board with none, and the bars are then not even read. The
hourly board over the 218-name F&O universe: **9.4s without it, 10.9s with**.
The 1.5s is pivot arithmetic alone, since `TickReader` has already memoised the
bars.

#### What it lists, measured

As of 17–18 Dec 2026, against the settled cache: **4 names daily, 1 hourly, 0
weekly**, against 42/44/49 for the full-stack list on the same boards. The
filter is doing what it was asked to do.

#### This is a watchlist, not a signal — and here the measurement is explicit

`stack_backtest/README.md` backtested exactly this entry on Nifty 500 daily
bars, 2012–2026. **26,724 trades, 47.0% win against the 54.8% a 2% target over
a 1.93% stop needs, −0.262R per trade, t = −13.44**, both out-of-sample halves
negative. Nearly half of all trades gapped through a level and one in five
exited by gapping *through* the stop.

Capping it to the five best setups a week did not rescue it under either
definition of "best": ranking by reward:risk made it three times worse
(−0.881R, because the tightest stops are exactly what the gaps destroy), and
ranking the other way recovered only to −0.158R.

So the list is a shape worth pulling up a chart for. Traded as a signal it lost
money on every timeframe, stop, target and filter tried.

### LL CRC: the lower-low reclaim, and the one positive measurement here

One per NSE board — `{h,d,w}_bull_llcrc`. Lower Low, **C**lose back through
that candle's high, **R**etest down inside it, **C**lose through again.

There were four variants per board: the completed reclaim, the armed retest,
and both again gated on the full stack. Three of the four were removed on
request and the completed reclaim is what is listed now. The measurements
below were taken while all four existed, and are left as they were taken —
`llcrc.ARMED` is still a state the adapter reports and the engine still
reaches it, so the armed rows still describe real behaviour; they simply no
longer have a panel.

**The pattern is not implemented here.** `LLReclaim/llreclaim/engine/` is a
pure state machine whose sequence *is* the requested one, state for state, and
`backend/app/llcrc.py` is an adapter that feeds it this app's bars and records
what it knew at each bar's close. Reimplementing it would have created a second
definition of the strategy, and the two would disagree on the one bar every
scan is about.

`dowbreak.armed_levels` was not reusable for the same reason the swing-high
scanner could not reuse it: this level comes from the board's own bars, not
from daily structure.

#### Verified against the CLI, which is the strongest check available

`llr.py scan --interval 1d` has been read against charts for months. Run side
by side on 2026-12-17, over the same 495 names:

| | CLI | this adapter |
|---|---|---|
| live setups | 10 | 10 |
| triggered on the last bar | 0 | 0 |
| within 3% of the trigger | 6 | 6 |

Every one of the six matched number for number — BATAINDIA 609.05/593.10,
MUTHOOTFIN 2500.10/2450.60, ARE&M 727.95/713.30, REDINGTON 315.95/302.30,
NTPCGREEN 81.41/79.65, PFOCUS 247.50/222.20 — including both `SWEPT` tags.
A disagreement here would have meant the adapter was feeding the engine
something different from what the CLI feeds it.

**This check covered `1d` only, and shipping it on three boards was the gap.**
The hourly board was never compared, and that is where the pattern degenerates —
see the next section. It has since been compared, on `--interval 60m --preset
swing` over 478 symbols at the same last bar (2026-12-18 13:15):

| | CLI | this adapter |
|---|---|---|
| retested / armed | 10 | 10 |
| triggered **on the last bar** | 4 | 4 |
| triggered, listed awaiting fill | 11 | — |

Both name-for-name: the armed ten identical, and ADANIGREEN, ASIANPAINT, IRFC
and TATAELXSI on the trigger. The third row is the documented difference rather
than a disagreement — the CLI keeps a completed setup on screen until it fills,
while `triggered_here` reports it once, at the bar the engine knew. So the
adapter was never the problem; the *scope* of the verification was.

#### The reclaim has to be a real one

Reported from the UI as *"the LL candle's high is not at all broken once"*. It
had been broken — PRESTIGE armed on 2026-12-21 with a close of 1650.60 against a
1649.50 trigger — by **1.10 points, 0.067%**, on a gap-down bar that opened *at*
its high, so nothing had ever traded through the price being reclaimed.

Nothing was miscomputed. `llr.py scan` on the same settled bars agrees that no
setup exists, truncating the series never changes a past verdict, and the state
machine reached RETESTED by its own rules. **"Closed through the high" is simply
satisfied by a single tick**, and the engine has no notion of how far.

| | hourly | daily |
|---|---|---|
| median breach of the LL high | **0.565%** | 1.977% |
| 25th percentile | 0.230% | 0.797% |
| LL candle is a 09:15 session-open bar | **43%** | — |
| LL candle's high == its open | 13% | 10% |

The hourly figures are the cost of `allow_overnight_carry=True` on an intraday
board: an overnight gap-down makes the session's first bar a pivot low far more
often than chance, and such a bar frequently opens at its high. The measured
edge behind this pattern (+0.228 R, t = +4.11) is a **daily** result, and the
two columns above are most of the difference.

So both LL CRC conditions now require the break to be real: the reclaim close
must clear the LL candle's high by **≥ 0.30%** (`MIN_BREACH_PCT`), and that
candle must have traded above its own open (`require_ll_upper_wick`). Applied as
a rule over the generated scanner tuple, so a variant added later inherits it.
At one settled instant, across the four panels that existed then:

| panel | before | after |
|---|---|---|
| `h_bull_llcrc_armed` | 10 | **2** |
| `h_bull_llcrc` | 4 | **2** |
| `d_bull_llcrc_armed` | 3 | **0** |
| `w_bull_llcrc_armed` | 6 | **5** |

All four reported names drop — PRESTIGE 0.067% on a gap-open candle, OBEROIRLTY
0.088%, HCLTECH 0.193% on a gap-open candle, IDEA 0.271%.

**0.30% is a judgement, not a measured optimum.** LLReclaim has a backtest that
could sweep it properly and has not been asked to. Said here rather than left to
read as tuned.

##### The bug this found in the adapter

The first implementation accumulated the high-water mark as the walk advanced
and reported a **negative** breach on OBEROIRLTY — impossible for a setup that
reached RETESTED, since reaching it required a close through the level.
`replay_confirmation_window=True` replays the bars between a pivot and its
confirmation *inside a single* `on_bar`, so a breach occurring in that window
never surfaces to the caller's loop. `Reclaim.best_close` is now read off the
series by slice instead, bounded by the setup's own expiry. The invariant — no
armed or triggered setup may report a non-positive breach — is a test, checked
against 6,718 real occurrences.

#### Two settings that would have emptied three boards silently

**`allow_overnight_carry` must be True.** Its default is False, which is right
for the intraday strategy it was written for: a pivot from a session no longer
being traded is rejected, and nothing survives the closing bell. On the daily
and weekly boards every bar **is** its own session, so the default would reject
every pivot and three boards would return empty lists forever — never raising,
and looking exactly like a quiet market. `test_llcrc.py` asserts the setting on
all three boards *and* that a daily setup can actually form.

**`triggered_here`, not `state is TRIGGERED`.** The state persists; the
`Signal` is stamped once. Listing on the state would relist a name every bar it
stayed there, which is the inflation the Dow and swing-break scanners each
guard against separately.

And `signal_bar`, not `trigger_bar`: a pivot low is only knowable
`pivot_strength` bars after it forms, so when the pattern completes inside that
window the engine replays it, and `Signal` carries both the bar that completed
the pattern and the bar after whose close the engine *knew*. A scanner is in
exactly the runner's position, so it keys on the latter.

#### Armed is a separate list, not a looser one

A completed CRC has already had its trigger close, so the move is underway by
the time the board shows it. The armed list — retest in, final close missing —
is the one still ahead of you. Different propositions, different metric
columns: **clear by** for the completed, **room to** for the armed.

Both name the **reclaim level** in the row rather than the binding barrier.
That is a deliberate override of `evaluate`'s `max(exceeded)`, because on the
stack-filtered variants the 200 SMA is usually the highest level cleared and
the generic logic would report the average, burying the one number these panels
exist to show.

#### The stack-filtered pair is rare, and that is structural

Measured over the full daily history of all 497 symbols:

| | occurrences | above the whole stack |
|---|---|---|
| triggered | 2,652 | **94 (3.5%)** |
| armed | 10,892 | **4 (0.04%)** |

Not a bug — the two conditions pull opposite ways. The engine needs
`SwingStructureTrend` to confirm a **downtrend** (three consecutive lower highs
and lower lows) before it will arm a long, and a name in that condition is
nearly always below its own moving averages. Requiring it to be above all three
CPRs and all three SMAs asks for the reversal and the trend to hold at once.
On 2026-12-17 all three armed daily names were below *every* SMA, including the
20 — ARE&M at 714.80 against 726/727/813, MUTHOOTFIN at 2464 against
2538/2590/3009.

`_full` still fires about seven times a year across the universe. `_full_armed`
fired **four times in fourteen years** and is empty for practical purposes: an
armed setup sits below its trigger by definition, so the whole stack would have
to sit under the retest low. Both are kept because both were asked for, and the
numbers are recorded so an empty panel reads as a rare shape rather than a
broken scan.

#### What it is worth — and this one is not like the others

`LLReclaim/README.md`: the **daily long** with `swing_structure`, on Nifty 500,
returns **+0.228 R/trade over 777 portfolio trades, t = +4.11, PF 1.35**, net of
delivery costs, beating a random-entry control in all four sub-periods. It is
the only setup in this toolchain with a positive measurement behind it, which is
why `llcrc.py` pins that same trend filter rather than choosing its own.

That result is **daily and long**. The hourly and weekly boards run the same
engine on different bars and carry no such measurement — LLReclaim's own summary
records the 15m variants as not working. Those two are watchlists.

## Dating the breakout, not just finding it

`h_bull_full` asked "is price above the stack", which is a **state**. What the
board is for is the **event**. A name that cleared every CPR and every average
on Monday was still at the top of Wednesday's list, and the list grew all week.

Every directional CPR/SMA scanner now also requires that **the breakout began in
the session being scanned**: the conditions hold now and did *not* hold at the
previous session's close. `Scanner.fresh_sessions` carries it — negative
disables the check, `0` means "began in this session". Zero is a real setting,
which is why it cannot double as the off switch; the convention is
`SwingParams.fresh_sessions`' and is kept deliberately identical.

### Two rules taken from `CPR/cprscan/swing.py` rather than rediscovered

**Dated on session closes, not on bars.** `_cross_index`'s docstring records
what the obvious implementation does: on 2026-12-02 HDFCBANK had been above its
barrier since early November, dipped below the weekly TC for three hourly bars
from 09:15 and recovered at 12:15 — a bar-counting rule called that "crossed 3
bars ago" and sorted a month-old breakout to the top of a list whose whole
purpose is finding new ones. Any name oscillating around its levels re-arms that
clock every time it wobbles, so **the names that look freshest are the ones that
have sat there longest**. A session close is the smallest unit an intraday
wobble cannot re-arm. `test_freshness.py` carries that bug as a named test.

**Each bar judged against its own levels.** `_beyond_at`: the weekly CPR steps
weekly and the averages move every bar, so reusing today's levels misdates every
crossing. This is why `SymbolView.prior_session` is a whole **view** and not a
number — `prev_close` is the other thing, a previous close against *today's*
level, which is right for a fixed pivot like a swing high and wrong for an
average. HDFCBANK's daily TC was 877.51 on 16 Dec and 874.34 on the 17th; the
comparison that dates the crossing has to use the first.

### Which scanners are dated, and which are deliberately not

| | dated | why |
|---|---|---|
| full stack, band rungs (18 scanners) | **yes** | a crossing is exactly what they report |
| narrow CPR, squeeze (5) | no | a squeeze is a *state*; `swing.py:604` reaches the same conclusion |
| Dow reversals (4) | no | `_dow_hit` already requires the previous bar to have been on the other side |
| swing-high breakout (3) | no | `_swing_break_ok` dates its own break, per bar |
| LL CRC (3) | no | the engine's state machine dates its own trigger |

The three undated groups are *stricter* than a session gate, not looser. Adding
one on top would mean two rules had to be read together to know what a panel
contains. The partition is asserted over the whole registry rather than per id,
so a scanner added later lands on one side of it by construction.

### What it does to the lists

Real cache, 497 symbols, 17–18 Dec, before → after:

| panel | before | after |
|---|---|---|
| `h_bull_full` | 93 | **41** |
| `h_bear_full` | 111 | **59** |
| `d_bull_full` | 76 | **55** |
| `d_bear_full` | 86 | **20** |
| `w_bull_full` | 48 | **23** |
| `w_bear_above200` | 73 | **12** |
| `d_squeeze`, `d_narrow_monthly_cpr`, `d_bull_swingbreak`, `d_*_dowbreak`, the daily LL CRC panels | — | **unchanged** |

Roughly halved, and the undated panels byte-identical — which is the partition
holding in production rather than only in a test.

**The names are dated, not lost.** Over twelve daily sessions, every one of the
76 names standing above the stack on 17 Dec was reported fresh on some session
in the window — nothing is permanently invisible, it is reported on the day it
happens. The per-session fresh count ran 19–76 and the twelve-session union
reached 217, which is the honest shape: names cross, and some fall back.

**Spot-checked by hand.** HDFCBANK, one of the twenty-one names dropped from
`d_bull_full`, closed 879.00 on 16 Dec against its own daily TC of 877.51,
weekly 866.09, monthly 843.35 and averages at 857.00 / 780.85 / 773.91 — above
all of it, a session early. Dropping it is correct, not an off-by-one.

### Cost

One extra view per symbol per mode, shared by every scanner on the board, built
only when some scanner asks for it. **+0.6s hourly (29.3 → 29.9s), +0.3s daily,
negligible weekly.** Affordable only because the reads go through `TickReader`:
the same past-session view costs 18.8s raw against 0.29s memoised. Building
full-history per-bar averages instead would have cost ~24s a board and is not
needed, because the window is one session and so exactly one past evaluation is
required.

### `run(fresh_sessions=...)`

An override of every scanner's setting at once, the same shape as `sma_periods`.
`None` means "each scanner decides". The parity suite passes `-1` so both it and
the CPR CLI run undated — that suite exists to check two codebases read the same
bars, averages and CPRs, and a dating rule on one side only would convert a
level disagreement into an arithmetic one.

## Filtering by universe

Six buttons under the timeframe tabs: **All, F&O, Nifty 50, Nifty 100, Nifty
200, Nifty 500**, from `universe.offer` in `backend/config/settings.yaml`. All
is selected on load, so nothing a tick found is hidden behind a filter on first
look.

### "All" is resolved, not configured

`all` is **not** one of CPR's named lists. This app resolves it to the union of
the other offered lists — which is precisely the set the board already scans —
so it is the *unfiltered view of the run* rather than a sixth index, and it
costs nothing.

Writing it into CPR's `universe.yaml` instead would have been a second
definition of the same set. The moment `universe.offer` changed, the two would
disagree and the board would hide rows under a button labelled "All", which is
the one thing that button must never do. Resolved from `offered()` in
`config.universe`, it cannot. Two consequences follow and are both tested:
`scan_universe` must skip `all` while building the union it is made of, or the
lookup recurses; and `all` alone in `universe.offer` is an empty union, so
`Settings.check()` rejects it rather than letting the board scan nothing while
looking configured.

One caveat worth stating, since All is now the default: **hourly history
outside F&O is thinner** — 19 of the 497 have no `60m` file at all — so an
hourly panel is quieter per name under All than under the F&O filter. The
runner already counts and reports the symbols it could not read.

**The board scans the union once and filters rows when they are read.** That
works because the union is barely larger than its largest member: every Nifty
tier is a strict subset of Nifty 500, and F&O contributes exactly one name
outside it (`UJJIVANSFB`), so the scan covers **497 symbols** and one run
answers every filter. Switching a button costs a database read. Re-scanning per
universe would have cost 24 seconds a click.

Filtered **server-side**, so membership has one definition — CPR's
`universe.yaml` — and the per-panel counts stay true.

**Measured cost of widening the scan** (settled cache, no live fetch):

| board | F&O (218) | union (497) | with the LL CRC engine |
|---|---|---|---|
| hourly | 10.8s | 23.6s | **28.8s** |
| daily | 6.6s | 13.9s | **16.2s** |
| weekly | — | — | **7.5s** |

Ticks are five minutes apart at the closest. Cache coverage over the 497 is
478 on `60m` and 496 on `1d`; the runner already counts and reports the
symbols it could not read, so the shortfall is visible rather than silent.

### A row no filter can show is said out loud

A hit outside the *chosen* universe is the filter working. A hit outside **every
offered** universe cannot appear under any button — a stored run from before
`universe.offer` changed, or an index list revised since — and it would vanish
with no explanation. `service._drift_note` names those symbols in a banner,
because an empty board is otherwise indistinguishable from a quiet market.

## The forex board: a second market

Five pairs — EURUSD, USDJPY, USDCHF, USDCAD, GBPUSD — and two scanners,
`fx_bull_full` and `fx_bear_full`: the candle closed beyond every CPR and every
SMA, in each direction. Nothing else was asked for, and a board full of untested
lists is worse than a small one.

**Gold was asked for and dropped.** `XAUUSD=X` and `XAU=X` both 404 on this
provider. The nearest substitute is `GC=F`, COMEX futures rather than spot, and
it has a daily 17:00–18:00 ET maintenance break — hour 17 is simply missing from
its data. That is a second session shape for one symbol. The five remaining pairs
are all continuous Mon–Fri, so the market model gained exactly one entry.

### Why this needed a change to the lowest layer

`llreclaim/bars.py` had exactly one session, hardcoded to 09:15–15:30, and
`bar_end` **clips every intraday bar to the close**. Measured before the fix:

```
bar 17:00 -> bar_end 2026-12-18 15:30  complete_now=True
bar 22:30 -> bar_end 2026-12-18 15:30  complete_now=True
```

An end *earlier than the bar's own start*. For a 24-hour instrument that means
every evening bar reads complete while it is still accumulating — the precise
failure this app exists to prevent — and since that module also holds the
forming-bar guard, `cache.merge` would have written them.

So `Market` carries the session, and `session_end`, `bar_end`,
`bar_is_complete` and `drop_forming` all take `market: Market = NSE`. **The
default is the whole safety argument**: every existing caller is untouched, and a
test pins it, because CPR, DowBreakout and the three NSE boards all rest on that
arithmetic. Their suites moved by zero tests — 134, 69 and 229.

For a continuous market the arithmetic is *simpler*, not harder: intraday
`bar_end = ts + span`, no clip. A mid-session halt needs no special case either,
since it shows up as a missing stamp rather than a wrong end.

### Boards, because two of them read 60m

Until forex, `timeframe` was both a board's identity and the bars it reads —
`"60m"` meant "the hourly board" and "sixty-minute bars" interchangeably. The
forex board reads 60m in production, so those split into `Board(id, market,
interval, universe)`. The three NSE ids stay as they are, because they are
already written into `scan_run` rows, the `?timeframe=` parameter and the
frontend tabs; renaming them would cost a store migration to buy nothing.

### Its own cache, and no live store

Forex bars live at `backend/data/forex/`, read through CPR's `BarCache` and
written through LLReclaim's with `market=FOREX`. Both reused, neither
reimplemented.

Separate from `LLReclaim/data/bars/` because three other projects read that
without asking what is in it, and a currency pair has no sector, no rupee
turnover and no 15:30 close. Under ScannerApp rather than LLReclaim because
forex history is re-fetchable — the provider serves 730 days of 60m — whereas the
NSE intraday window is 60 days and is the reason that cache has a backup script.

The forex board does **not** use the live store. That store exists because the
shared NSE cache must hold only settled bars; the forex cache is this app's own
and its writer already refuses a forming bar under the right market's rules. One
mechanism instead of two, for the market that actually needs it.

`EURUSD=X` needs no filename mangling (`=` is safe and CPR substitutes only `&`
and `/`), and the fetcher already refused to suffix it — `is_native_ticker` keys
on the `=`, so `EURUSD=X.NS` was never a risk. Both are pinned by test anyway.

### What it was built for

The scheduler had never fired a tick by itself. Every run in `scan_run` was
triggered by hand, and the NSE boards could not prove otherwise until the market
reopened. Forex trades 24×5, so it could prove it the same evening — and did:

```
20:20:00 Running job "forex 5m every 5m" (scheduled at 2026-12-18 20:20:00+05:30)
20:20:01 forex 5m: 5/5 pairs, 42060 bars on disk
20:20:01 forex tick: 5 scanned, 0 hits, 10 cache reads
20:20:01 forex run 7: ok, 0 hits
20:20:01 Job ... executed successfully, next run at: 2026-12-18 20:25:00 IST
```

The guard works on live data too. Fetched at 20:17 with the clock mid-candle:
the 20:10 five-minute bar written, the forming 20:15 one **held back**, and
today's daily bar held back as well — under FX rules it runs to midnight, not to
15:30. Weekly and monthly read forming, correctly.

One hit was verified by hand, the same way BEL was on the weekly board: EURUSD
closed 1.06792 against a daily BC of 1.06795 — through it by 0.003%, matching the
reported distance — below the weekly BC (1.08555), the monthly BC (1.10080) and
all three averages, with the barrier correctly the *lowest* level undercut.

### A known limitation, stated rather than engineered around

`Bar.session` converts to IST, so forex bars between 00:00 and 03:30 IST carry
the *next* day's session. A tick in that window sees a session one day ahead.
Fixing it properly means a per-market `Bar.session`, which ripples through four
projects; the 60m production board never fires then, and the 5m test board only
does if left running overnight.

## Out of scope

Order placement, alerting (LLReclaim already has WhatsApp/Twilio), auth,
multi-user, deployment, and any change to the backtest engines. Also no change to
`llreclaim/sources/cache.py`: the shared cache keeps containing only settled
bars, and this app works around that rather than relaxing it.

Credentials come from the environment only — `CALLMEBOT_APIKEY`,
`TWILIO_AUTH_TOKEN` and the rest — never from `settings.yaml`, which is
committed.
