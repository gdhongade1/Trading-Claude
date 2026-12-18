#!/usr/bin/env bash
#
# Back up, verify and restore the bar cache.
#
#   ./scripts/cache.sh backup  ~/Backups          # dated archive + manifest
#   ./scripts/cache.sh verify  ~/Backups/bars-YYYY-MM-DD.tar.zst
#   ./scripts/cache.sh restore ~/Backups/bars-YYYY-MM-DD.tar.zst
#   ./scripts/cache.sh status                     # what is here now
#
# WHY THIS EXISTS, AND WHY RE-FETCHING IS NOT THE SAME THING
#
# The cache accumulates. Every fetch adds and never evicts, so it reaches
# further back than any single download can -- and further back than the
# provider will now serve at all:
#
#   5m / 15m   yfinance serves  60 days   cache holds ~90
#   60m        yfinance serves 730 days   cache holds 1,105
#   1d         yfinance serves  10 years  cache holds 14
#
# So a fresh `llr.py fetch` on a new machine does NOT reproduce this directory.
# It produces a shorter one, silently, and every tool downstream keeps working
# and quietly answers a different question. That is the same failure as a stale
# cache -- correct arithmetic on the wrong input, with no error raised -- and it
# has already produced four wrong watchlists in this repo.
#
# Treat the cache as irreplaceable data, not as a build artefact.

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CACHE="$ROOT/LLReclaim/data"
NAME="bars-$(date +%Y-%m-%d)"

die() { printf '  error: %s\n' "$*" >&2; exit 1; }
say() { printf '  %s\n' "$*"; }

# Compression for a NEW archive. zstd is fast and parquet is already
# compressed, so the win is one file to move rather than real size reduction.
# gzip is the fallback.
if command -v zstd >/dev/null 2>&1; then
    EXT="tar.zst"; TARFLAG="--zstd"
else
    EXT="tar.gz";  TARFLAG="-z"
fi

# Compression of an EXISTING archive, read from its name rather than from what
# happens to be installed here.
#
# This is not the same question and conflating them was a bug. A .tar.zst
# written on a machine with zstd, carried to one without it, was read back with
# the gzip flag -- which fails with "not in gzip format", a message that points
# at the archive when the archive is fine. Restoring on a second machine is the
# whole point of this script, so that is precisely where it would have bitten.
archive_flag() {
    case "$1" in
        *.tar.zst)
            command -v zstd >/dev/null 2>&1 \
                || die "$1 is zstd-compressed and zstd is not installed here. Install it (brew install zstd) -- the archive is fine."
            printf -- '--zstd' ;;
        *.tar.gz|*.tgz) printf -- '-z' ;;
        *.tar)          printf -- '' ;;
        *) die "unrecognised archive type: $1 (expected .tar.zst, .tar.gz or .tar)" ;;
    esac
}

counts() {
    # interval -> file count, the cheap integrity check that catches a
    # truncated copy. Printed into the manifest and compared on verify.
    local base="$1"
    [ -d "$base/bars" ] || return 0
    for d in "$base"/bars/*/; do
        [ -d "$d" ] || continue
        printf '%s %s\n' "$(basename "$d")" "$(find "$d" -name '*.parquet' | wc -l | tr -d ' ')"
    done
}

cmd_status() {
    [ -d "$CACHE" ] || die "no cache at $CACHE"
    say "cache: $CACHE"
    say "size:  $(du -sh "$CACHE" | cut -f1)"
    echo
    printf '  %-10s %8s %10s\n' interval symbols size
    printf '  %s\n' "------------------------------"
    local total=0 n
    for d in "$CACHE"/bars/*/; do
        [ -d "$d" ] || continue
        n=$(find "$d" -name '*.parquet' | wc -l | tr -d ' ')
        total=$((total + n))
        printf '  %-10s %8s %10s\n' \
            "$(basename "$d")" "$n" "$(du -sh "$d" | cut -f1)"
    done
    printf '  %s\n' "------------------------------"
    # Printed as a single number because that is what a restore is checked
    # against: compare it with the manifest's counts, not with a figure
    # remembered from a README, since the cache grows every session.
    printf '  %-10s %8s\n' total "$total"
}

cmd_backup() {
    local dest="${1:-}"
    [ -n "$dest" ] || die "usage: cache.sh backup <destination-dir>"
    [ -d "$CACHE" ] || die "no cache at $CACHE"
    mkdir -p "$dest"
    local archive="$dest/$NAME.$EXT"
    [ -e "$archive" ] && die "$archive already exists -- move it or wait a day"

    say "archiving $CACHE -> $archive"
    # Archived relative to LLReclaim/ so restore lands as LLReclaim/data/...
    tar $TARFLAG -cf "$archive" -C "$ROOT/LLReclaim" data

    { echo "# bar cache manifest"
      echo "created      $(date -u +%Y-%m-%dT%H:%M:%SZ)"
      echo "source       $(hostname):$CACHE"
      echo "archive      $(basename "$archive")"
      echo "archive_size $(du -h "$archive" | cut -f1)"
      echo "live_size    $(du -sh "$CACHE" | cut -f1)"
      echo "# interval file counts at archive time"
      counts "$CACHE"
    } > "$dest/$NAME.manifest"

    say "done: $(du -h "$archive" | cut -f1)"
    say "manifest: $dest/$NAME.manifest"
    say ""
    say "Keep at least one copy OFF this machine. The intraday history in here"
    say "cannot be downloaded again at any price."
}

cmd_verify() {
    local archive="${1:-}"
    [ -f "$archive" ] || die "usage: cache.sh verify <archive>"
    local manifest="${archive%%.tar.*}.manifest"
    local flag
    flag=$(archive_flag "$archive")

    say "reading $archive"
    local n
    n=$(tar $flag -tf "$archive" | grep -c '\.parquet$' || true)
    say "parquet files in archive: $n"

    if [ -f "$manifest" ]; then
        local expected
        expected=$(awk '/^[0-9a-z]+ [0-9]+$/ {s+=$2} END {print s+0}' "$manifest")
        say "manifest expects:         $expected"
        [ "$n" = "$expected" ] \
            && say "MATCH - archive is complete" \
            || die "MISMATCH - archive is short by $((expected - n)) files"
    else
        say "no manifest beside the archive; count not cross-checked"
    fi

    # Per-interval counts straight out of the archive, so a shortfall is
    # attributed to an interval rather than just to a total.
    echo
    printf '  %-10s %10s %10s\n' interval archive live
    printf '  %s\n' "--------------------------------"
    local live_counts=""
    [ -d "$CACHE" ] && live_counts=$(counts "$CACHE")
    tar $flag -tf "$archive" \
        | grep '\.parquet$' \
        | awk -F/ '{print $3}' \
        | sort | uniq -c \
        | while read -r num interval; do
            local here="-"
            [ -n "$live_counts" ] && \
                here=$(printf '%s\n' "$live_counts" \
                       | awk -v i="$interval" '$1==i {print $2}')
            printf '  %-10s %10s %10s\n' "$interval" "$num" "${here:--}"
        done
    [ -n "$live_counts" ] && say "" && \
        say "'live' differing from 'archive' is expected if you have fetched since."
}

cmd_restore() {
    local archive="${1:-}"
    [ -f "$archive" ] || die "usage: cache.sh restore <archive>"
    local flag
    flag=$(archive_flag "$archive")
    if [ -d "$CACHE" ]; then
        say "A cache already exists at $CACHE"
        say "Restoring MERGES into it: same-named files are overwritten, others kept."
        say "That is usually what you want, but stop here if it is not."
        printf '  type RESTORE to continue: '
        read -r reply
        [ "$reply" = "RESTORE" ] || die "aborted"
    fi
    mkdir -p "$ROOT/LLReclaim"
    tar $flag -xf "$archive" -C "$ROOT/LLReclaim"
    say "restored into $CACHE"
    echo
    cmd_status
}

case "${1:-}" in
    backup)  shift; cmd_backup  "$@" ;;
    verify)  shift; cmd_verify  "$@" ;;
    restore) shift; cmd_restore "$@" ;;
    status)  shift; cmd_status  "$@" ;;
    *) sed -n '2,30p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//' ; exit 1 ;;
esac
