"""Backtest of the hourly full-stack long entry.

Entry: an hourly candle CLOSES above the daily, weekly and monthly CPR and above
the 20/50/200 hourly SMA. Target 1%. Stop at the latest confirmed hourly swing
low.

This is the `h_bull_full` scanner in `ScannerApp/backend/app/registry.py`
measured rather than restated — same condition, so the backtest answers a
question about the board that is actually run.
"""
