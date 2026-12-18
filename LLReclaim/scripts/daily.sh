#!/usr/bin/env bash
#
# The daily routine: refresh bars, then alert on what triggered.
#
#   ./scripts/daily.sh              dry run — prints, sends nothing
#   ./scripts/daily.sh --send       deliver over WhatsApp
#
# Run after the close (NSE closes 15:30 IST; Yahoo settles the daily bar a
# few minutes later, so 16:30 is safe).
#
# Exits non-zero if a step fails, so cron will tell you rather than going
# quiet — a silent alerting pipeline is indistinguishable from a quiet market.

set -euo pipefail

cd "$(dirname "$0")/.."

SEND_ARGS=()
VIA="${LLR_NOTIFY_VIA:-console}"

for arg in "$@"; do
  case "$arg" in
    --send) SEND_ARGS+=("--send") ;;
    --via=*) VIA="${arg#*=}" ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done

echo "== refreshing bars =="
# The weekly+daily screen needs both series, and the S/R levels need both
# too. Skipping 1wk would silently leave the screen reading a stale trend.
#
# No --index here ON PURPOSE. It used to say `--index nifty200`, which kept
# refreshing 200 symbols after universe.default moved to nifty500 — so the
# screen below ran over 500 names while only 200 of them had current bars.
# Omitting the flag means one place decides the universe: config/settings.yaml.
python3 llr.py fetch --interval 1d  -q
python3 llr.py fetch --interval 1wk -q
# 60m had no scheduled owner until 2026-12-18. It was refreshed only as a side
# effect of running `cpr.py swing`, which calls CPR's maybe_refresh — so on days
# nobody ran a swing scan it simply stopped. Found at 1d current through 17 Dec
# while 60m had stopped on the 15th, which left every HOURLY average jumping two
# sessions: correct arithmetic over the wrong window, and nothing raised.
#
# ScannerApp now needs 60m every trading hour, so it gets a real owner here as
# well as its own post-close settle. Both are safe at any hour now that
# `cache.merge` refuses bars whose period has not closed.
python3 llr.py fetch --interval 60m -q

echo "== paper book =="
python3 llr.py paper

echo "== alerting =="
# macOS ships bash 3.2, where "${arr[@]}" on an EMPTY array trips `set -u`.
# The ${arr[@]+...} guard expands to nothing when the array is unset.
python3 llr.py alert --via "$VIA" ${SEND_ARGS[@]+"${SEND_ARGS[@]}"}
