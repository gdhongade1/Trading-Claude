"""Turn a scan into a WhatsApp message.

Written for a phone screen: short lines, no table alignment (proportional
fonts destroy it), and the actionable part first. Every number a decision
needs — entry trigger, stop, distance, S/R strength — is on the line with
the symbol, so the message is usable without opening a chart.
"""

from __future__ import annotations

from datetime import date

from ..engine.states import SetupState

# WhatsApp accepts far more, but a message that needs scrolling on a phone
# stops being read. Truncation is explicit rather than silent.
MAX_ROWS = 12


def _risk_pct(trigger: float, stop: float) -> float:
    return abs(trigger - stop) / trigger * 100.0 if trigger else 0.0


def compose(res, as_of: date | None = None, max_rows: int = MAX_ROWS) -> str:
    """Build the message. Returns '' when there is nothing worth sending."""
    triggered = list(res.fired)
    close = [s for s in res.live if s.state is SetupState.RETESTED]
    building = [s for s in res.live if s.state is not SetupState.RETESTED]

    if not triggered and not close:
        return ""

    # Stamp the BAR's session, not the wall clock. They differ on a holiday,
    # over a weekend, and — the one that matters — while today's bar is still
    # forming, when a signal can appear and then vanish before the close.
    session = res.last_bar.date() if res.last_bar else (as_of or date.today())
    stamp = session.strftime("%d %b %Y")
    lines = [f"*LLReclaim* {stamp}", f"_{res.interval} · {res.trend_filter}_"]

    if session >= (as_of or date.today()):
        lines.append("⚠️ _today's candle may still be forming — "
                     "these can change by the close_")

    if triggered:
        lines.append("")
        lines.append(f"*TRIGGERED ({len(triggered)})* — entry next open")
        for r in triggered[:max_rows]:
            risk = _risk_pct(r["trigger"], r["stop"])
            tag = " ⚡swept" if r.get("swept") else ""
            sr = f"  S/R×{r['level_strength']}" if r.get("level_strength") else ""
            lines.append(f"• *{r['symbol']}*  entry ~{r['trigger']:g}  "
                         f"SL {r['stop']:g}  (risk {risk:.1f}%){sr}{tag}")
        if len(triggered) > max_rows:
            lines.append(f"  …and {len(triggered) - max_rows} more")

    if close:
        lines.append("")
        lines.append(f"*CLOSE TO TRIGGER ({len(close)})*")
        for s in close[:max_rows]:
            r = s.as_row()
            sr = f"  S/R×{s.level_strength}" if getattr(s, "level_strength", 0) else ""
            tag = " ⚡" if r["swept"] else ""
            lines.append(f"• *{r['symbol']}*  close >{r['trigger']:g} "
                         f"({r['to_trigger_%']:+.2f}%)  SL {r['invalidate']:g}{sr}{tag}")
        if len(close) > max_rows:
            lines.append(f"  …and {len(close) - max_rows} more")

    if building:
        lines.append("")
        lines.append(f"_{len(building)} more setups building_")

    lines.append("")
    lines.append("_Not advice. Verify on your chart before acting._")
    return "\n".join(lines)


def signal_keys(res, as_of: date | None = None) -> list[str]:
    """Stable identifiers for what this message covers.

    Keyed on symbol, state and the pivot candle rather than on the date, so
    a setup that sits in RETESTED for a week is announced once instead of
    every morning. A state change re-announces, because that is news.
    """
    keys = []
    for r in res.fired:
        keys.append(f"fired:{r['symbol']}:{r['triggered']}")
    for s in res.live:
        if s.state is SetupState.RETESTED:
            keys.append(f"{s.state.value}:{s.symbol}:{s.ll_ts:%Y-%m-%d}")
    return keys
