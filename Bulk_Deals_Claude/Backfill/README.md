# Backfill/

Drop **date-range** bulk & block deal exports here, then run:

```bash
python3 bulk.py backfill --dry-run    # coverage report, writes nothing
python3 bulk.py backfill              # ingest
```

These are the same Trendlyne "Bulk and Block Deals" exports you already put in
`DailyDeals/`, but covering a span of dates rather than one. A year per file is
a convenient size. Overlapping ranges are safe — the ledger keys every row, so
re-ingesting the same deal twice is a no-op, and the report tells you how many
rows were already known.

Nothing here is archived or deleted. The folder is a source of record you can
re-run against at any time.

## Why this matters

The simulator can only trade signals it can see, and it needs the trailing
90 days of deal history at each signal date to build the institutional ladder.
As of the last run the ledger held 78 sessions in 2026 and single digits in most
earlier years — against roughly 250 trading days a year. `backfill --dry-run`
prints that table; the gaps in it are the gaps in any conclusion the backtest
reaches.

Aim for 2018 onward. That spans a drawdown, a recovery, a bull run and a
rate cycle, which is the minimum needed before an expectancy figure describes
anything other than the last few months.
