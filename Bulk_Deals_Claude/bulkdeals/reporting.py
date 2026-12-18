"""Report assembly and rendering (txt / md / html / json).

Every artefact carries the generation timestamp, code version and config hash,
so a stale file on disk can never be mistaken for a current one.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field, asdict
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd

from .logging_setup import get_logger
from .paths import ensure_dir
from .version import CODE_VERSION

log = get_logger("report")

STATUS_ICON = {"ACCEPT": "[ACCEPT]", "WAIT": "[WAIT — pullback only]",
               "REJECT": "[REJECT]", "NO_DATA": "[NO DATA]"}
SEV_ICON = {"INFO": "  ok ", " WARN": "warn", "WARN": "warn", "ERROR": "FAIL"}


def missing(value: Any) -> bool:
    """None, NaN and NaT all mean 'no data'.

    NaN is truthy, so `if value:` silently lets it through and prints "Rs nan".
    A column built from a list containing None becomes float NaN in pandas,
    which is exactly how unresolved quotes reach the renderers.
    """
    if value is None:
        return True
    if isinstance(value, float):
        return math.isnan(value)
    try:
        return bool(pd.isna(value))
    except (TypeError, ValueError):
        return False


def cr(value: float | None) -> str:
    """Rupees in the unit a reader expects: crore, lakh, or plain."""
    if missing(value):
        return "n/a"
    a = abs(value)
    if a >= 1e7:
        return f"Rs {value/1e7:,.2f} cr"
    if a >= 1e5:
        return f"Rs {value/1e5:,.2f} lakh"
    return f"Rs {value:,.0f}"


def rs(value: float | None, dp: int = 2) -> str:
    if missing(value):
        return "n/a"
    return f"Rs {value:,.{dp}f}"


def qty(value: float | None) -> str:
    if missing(value):
        return "n/a"
    return f"{int(value):,}"


def pct(value: float | None, dp: int = 1) -> str:
    if missing(value):
        return "n/a"
    return f"{value:.{dp}f}%"


def dates_label(dates: list[str] | None, max_shown: int = 3) -> str:
    """Transaction dates, collapsed to a range once there are too many to list."""
    if not dates:
        return "—"
    if len(dates) <= max_shown:
        return ", ".join(dates)
    return f"{dates[0]} … {dates[-1]} ({len(dates)} sessions)"


@dataclass
class DeepDiveReport:
    stock: str
    symbol: str | None = None
    source_file: str = ""
    generated_at: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    code_version: str = CODE_VERSION
    config_hash: str = ""
    lookback_days: int = 90
    window_start: str = ""
    window_end: str = ""
    load_stats: dict = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    sanity: list[dict] = field(default_factory=list)
    quote: dict | None = None
    liquidity: dict = field(default_factory=dict)
    insider: dict = field(default_factory=dict)
    accumulators: list[dict] = field(default_factory=list)
    distributors: list[dict] = field(default_factory=list)
    tier_mix: list[dict] = field(default_factory=list)
    levels: dict = field(default_factory=dict)
    score: dict = field(default_factory=dict)
    supply: dict = field(default_factory=dict)
    structural_days: list[dict] = field(default_factory=list)
    ledger_context: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return asdict(self)


# --------------------------------------------------------------------------- #
# plain text


def render_txt(r: DeepDiveReport) -> str:
    L: list[str] = []
    line = "=" * 72
    L.append(line)
    L.append(f"INSTITUTIONAL INTELLIGENCE AUDIT: {r.stock.upper()}")
    L.append(line)
    L.append(f"generated   : {r.generated_at}")
    L.append(f"engine      : v{r.code_version}   config {r.config_hash}")
    L.append(f"source      : {r.source_file}")
    L.append(f"window      : {r.window_start} -> {r.window_end}  ({r.lookback_days}d lookback)")
    if r.symbol:
        L.append(f"symbol      : {r.symbol}")
    L.append("")

    # --- data audit ---------------------------------------------------------
    st = r.load_stats
    L.append("DATA AUDIT")
    L.append("-" * 72)
    L.append(
        f"rows: {st.get('raw_rows', 0)} raw -> {st.get('clean_rows', 0)} clean "
        f"| duplicates: {st.get('duplicate_rows', 0)} "
        f"| bulk/block roll-ups: {st.get('rollup_rows', 0)} "
        f"| combined {st.get('dedupe_ratio_pct', 0)}% "
        f"| junk: {st.get('junk_rows', 0)} | intraday: {st.get('intraday_rows', 0)}"
    )
    for c in r.sanity:
        if c["severity"] != "INFO":
            L.append(f"  [{c['severity']}] {c['message']}")
    for w in r.warnings:
        L.append(f"  [note] {w}")
    L.append("")

    # --- market context -----------------------------------------------------
    L.append("MARKET CONTEXT")
    L.append("-" * 72)
    if r.quote:
        q = r.quote
        L.append(f"last price   : {rs(q.get('last_price'))}  (as of {q.get('as_of')})")
        L.append(f"20d ADV mean : {qty(q.get('adv_shares'))} shares / {cr(q.get('adv_value'))}")
        L.append(f"20d ADV med. : {qty(q.get('adv_shares_median'))} shares / "
                 f"{cr(q.get('adv_value_median'))}   <- the honest liquidity figure")
        L.append(f"market cap   : {cr(q.get('market_cap'))}")
    lq = r.liquidity
    if lq:
        tag = {"PASS": "OK", "FAIL": "TOO ILLIQUID", "UNKNOWN": "UNVERIFIED"}.get(lq.get("verdict"), "")
        L.append(f"tradeability : [{tag}] " + " ".join(lq.get("reasons", [])))
        if lq.get("deal_to_adv_ratio"):
            L.append(f"               block = {lq['deal_to_adv_ratio']:,.0f}x a normal day's turnover")
    else:
        L.append("Market data unavailable (offline, or symbol unresolved).")
        L.append("Add an entry to config/symbols.yaml to enable price context.")
    L.append("")

    # --- conviction score ---------------------------------------------------
    sc = r.score
    if sc:
        L.append(f"CONVICTION SCORE: {sc.get('total', 0):.1f}/100   GRADE {sc.get('grade', '-')}")
        L.append("-" * 72)
        for c in sc.get("components", []):
            L.append(f"  {c['name']:<8} {c['points']:5.1f}/{c['max_points']:<5.0f} {c['detail']}")
        L.append("")

    # --- accumulators -------------------------------------------------------
    L.append("CONVICTION ACCUMULATORS (fund family, deduplicated)")
    L.append("-" * 72)
    if r.accumulators:
        L.append(f"  {'family':<30}{'shares':>14}{'value':>16}{'wavg':>10}   {'transaction dates'}")
        for a in r.accumulators:
            L.append(
                f"  {a['family'][:29]:<30}{int(a['quantity']):>14,}"
                f"{a['value']/1e7:>13,.1f} cr{a['wavg']:>10,.2f}   {dates_label(a.get('dates'))}"
            )
    else:
        L.append("  None. No CONVICTION-tier purchases in the window.")
    L.append("")

    if r.tier_mix:
        L.append("BUY-SIDE MIX BY TIER (agency/hedge desks are NOT conviction money)")
        L.append("-" * 72)
        for t in r.tier_mix:
            L.append(f"  {t['tier']:<12}{t['value']/1e7:>12,.1f} cr   {t['pct']:>5.1f}%   {t['families']}")
        L.append("")

    # --- supply -------------------------------------------------------------
    sp = r.supply
    if sp:
        L.append("SUPPLY SIDE — WHO SOLD")
        L.append("-" * 72)
        L.append(f"  dominant : {sp.get('description', 'n/a')}")
        L.append(f"  meaning  : {sp.get('implication', '')}")
        if sp.get("overhang_risk"):
            L.append("  RISK     : residual overhang expected from this seller class.")
        L.append(f"  promoter : {sp.get('promoter_note', '')}")
        for b in sp.get("breakdown", []):
            L.append(f"             {b['tier']:<12}{b['value']/1e7:>12,.1f} cr  {b['pct']:>5.1f}%")
        L.append("")

    # --- insider ------------------------------------------------------------
    ins = r.insider
    if ins:
        L.append("INSIDER & PROMOTER ACTIVITY (SAST filings)")
        L.append("-" * 72)
        L.append(f"  verdict  : {ins.get('verdict', 'NO_DATA')}")
        L.append(f"  {ins.get('headline', '')}")
        if ins.get("buyers"):
            L.append("  bought   :")
            for b in ins["buyers"]:
                L.append(f"     {b['person'][:40]:<42}{int(b['quantity']):>12,} sh  "
                         f"{cr(b['value']):>16}  [{b['tier']}]  {', '.join(b['dates'])}")
        if ins.get("sellers"):
            L.append("  sold     :")
            for b in ins["sellers"]:
                L.append(f"     {b['person'][:40]:<42}{int(b['quantity']):>12,} sh  "
                         f"{cr(b['value']):>16}  [{b['tier']}]  {', '.join(b['dates'])}")
        if ins.get("structural"):
            L.append("  STRUCTURAL (off-market / scheme — not a market trade):")
            for e in ins["structural"]:
                L.append(f"     {e['person'][:40]:<42}{int(e['quantity']):>14,} sh  "
                         f"{e['equity_pct']:>6.2f}% of equity  {e['action']} via {e['mode']}"
                         f"  {e['date']}")
        if ins.get("pledges"):
            L.append("  PLEDGED  :")
            for b in ins["pledges"]:
                L.append(f"     {b['person'][:40]:<42}{int(b['quantity']):>12,} sh  [{b['tier']}]")
        for n in ins.get("notes", []):
            L.append(f"  note     : {n}")
        L.append("")

    # --- levels -------------------------------------------------------------
    lv = r.levels
    L.append("TRADE MATRIX")
    L.append("-" * 72)
    if not lv or lv.get("status") == "NO_DATA":
        L.append("  No tradable level set — see reasons below.")
    else:
        L.append(f"  status         : {STATUS_ICON.get(lv['status'], lv['status'])}")
        if lv.get("action"):
            L.append(f"  ACTION         : {lv['action']}")
        if lv.get("entry_levels"):
            L.append("")
            L.append("  INSTITUTIONAL DEFENCE LADDER (where the money actually went in)")
            L.append(f"    {'':<4}{'price':>12}{'capital':>13}{'share':>8}  {'strength':<9}"
                     f"{'vs now':>9}  {'built on'}")
            for el in lv["entry_levels"]:
                marker = "->" if el["label"] == lv.get("target_level") else (
                    " +" if el["label"] == lv.get("defence_level") else "  ")
                dist = "—" if missing(el.get("distance_pct")) else f"{el['distance_pct']:+.1f}%"
                broken = "  [BREACHED]" if el.get("state") == "ABOVE_PRICE" else ""
                L.append(
                    f" {marker} {el['label']:<4}{el['price']:>12,.2f}"
                    f"{el['value']/1e7:>10,.0f} cr{el['capital_share_pct']:>7.0f}%  "
                    f"{el['strength']:<9}{dist:>9}  {', '.join(el['dates'])}{broken}"
                )
            L.append("    -> = entry level   + = defence behind it")
            L.append("")
        L.append(f"  conviction WAP : {rs(lv['conviction_wavg'])}  on {qty(lv['conviction_qty'])} shares "
                 f"({cr(lv['conviction_value'])})")
        L.append(f"  accum. range   : {rs(lv['zone_low'])}  ->  {rs(lv['zone_high'])}  (context)")
        entry_tag = f"{lv['target_level']} — institutional cost basis" if lv.get("target_level") \
            else "worst fill inside the zone"
        L.append(f"  ENTRY          : {rs(lv['entry_ref'])}  ({entry_tag})")
        stop_tag = f"below {lv['defence_level']}" if lv.get("defence_level") else "below the last level"
        L.append(f"  hard stop      : {rs(lv['stop'])}   ({stop_tag}, risk {pct(lv['risk_pct'])})")
        L.append(f"  target 1       : {rs(lv['target1'])}   R:R {lv['reward_risk_t1']:.2f}:1")
        L.append(f"  target 2       : {rs(lv['target2'])}   R:R {lv['reward_risk_t2']:.2f}:1")
        if lv.get("last_price"):
            L.append(f"  price now      : {rs(lv['last_price'])}  [{lv['price_state']}"
                     + (f", {lv['distance_to_zone_pct']:+.1f}% vs zone]" if lv.get("distance_to_zone_pct") is not None else "]"))
        if lv.get("reward_risk_now") is not None:
            L.append(f"  if bought now  : R:R {lv['reward_risk_now']:.2f}:1 to Target 1 "
                     f"(risk {pct(lv.get('risk_pct_now'))}) — the trade actually available today")
        if lv.get("calibrated"):
            L.append(f"  calibration    : {lv['calibration_note']}")
        if lv.get("position_shares"):
            L.append(f"  position       : {qty(lv['position_shares'])} shares "
                     f"({cr(lv['position_value'])}) at the entry reference")
            L.append(f"  loss if stopped: {cr(lv['loss_at_stop_inr'])} "
                     f"({lv['loss_at_stop_pct_of_capital']:.2f}% of capital, "
                     f"ceiling {cr(lv['max_loss_budget_inr'])})")
        for n in lv.get("position_notes", []):
            L.append(f"                   - {n}")
    for reason in (lv.get("reasons") or []):
        L.append(f"  * {reason}")
    L.append("")

    # --- structural days ----------------------------------------------------
    L.append("CAPITAL-WEIGHTED STRUCTURAL DAYS")
    L.append("-" * 72)
    if not r.structural_days:
        L.append("  No qualifying transfer days.")
    for d in r.structural_days:
        L.append(f"  #{d['rank']} {d['label']} — {d['date']}")
        L.append(f"     {d['label_note']}")
        L.append(f"     transferred : {qty(d['transfer_qty'])} shares @ VWAP {rs(d['vwap'])} = {cr(d['transfer_value'])}")
        L.append(f"     legs        : buy {qty(d['buy_qty'])} / sell {qty(d['sell_qty'])}"
                 + (f"  (asymmetry {d['leg_asymmetry_pct']:.0f}% — smaller leg used)" if d['leg_asymmetry_pct'] > 1 else ""))
        if d["top_sellers"]:
            L.append("     sold by     : " + ", ".join(
                f"{s['family']} [{s['tier']}] {cr(s['value'])}" for s in d["top_sellers"]))
        if d["top_buyers"]:
            L.append("     bought by   : " + ", ".join(
                f"{b['family']} [{b['tier']}] {cr(b['value'])}" for b in d["top_buyers"]))
        L.append("")

    if r.ledger_context:
        lc = r.ledger_context
        L.append("LEDGER CONTEXT (all history on file)")
        L.append("-" * 72)
        L.append(f"  {lc.get('total_deals', 0)} deals on record for this stock, "
                 f"{lc.get('first_seen', 'n/a')} -> {lc.get('last_seen', 'n/a')}")
        for f in lc.get("recurring_buyers", [])[:5]:
            L.append(f"  {f['family']:<32} {f['sessions']} buying session(s), {cr(f['value'])}")
        L.append("")

    L.append(line)
    L.append("Levels derive from CONVICTION-tier purchases only. Not investment advice.")
    return "\n".join(L)


# --------------------------------------------------------------------------- #
# markdown


def render_md(r: DeepDiveReport) -> str:
    lv, sc, sp = r.levels, r.score, r.supply
    M: list[str] = []
    M.append(f"# {r.stock.upper()} — institutional audit")
    M.append("")
    M.append(f"`generated {r.generated_at}` · `engine v{r.code_version}` · `config {r.config_hash}`")
    M.append("")
    M.append(f"**Window** {r.window_start} → {r.window_end} ({r.lookback_days}d) · **Source** `{r.source_file}`")
    M.append("")

    if sc:
        M.append(f"## Verdict — grade {sc.get('grade')} ({sc.get('total', 0):.0f}/100)")
    else:
        M.append("## Verdict")
    if lv:
        status = lv.get("status", "NO_DATA")
        badge = {"ACCEPT": "✅ ACCEPT", "WAIT": "🟡 WAIT — valid only on a pullback",
                 "REJECT": "❌ REJECT", "NO_DATA": "⚪ NO DATA"}[status]
        M.append("")
        M.append(f"**{badge}**")
        if lv.get("action"):
            M.append("")
            M.append(f"> {lv['action']}")
        M.append("")
        for reason in lv.get("reasons", []):
            M.append(f"- {reason}")
    M.append("")

    if lv and lv.get("entry_levels"):
        M.append("## Institutional defence ladder")
        M.append("")
        M.append("Where the money actually went in. `→` is the entry level, `+` the defence behind it.")
        M.append("")
        M.append("| | level | price | capital | share | strength | vs now | built on |")
        M.append("|---|---|---:|---:|---:|---|---:|---|")
        for el in lv["entry_levels"]:
            mark = "→" if el["label"] == lv.get("target_level") else (
                "+" if el["label"] == lv.get("defence_level") else "")
            dist = "—" if missing(el.get("distance_pct")) else f"{el['distance_pct']:+.1f}%"
            broken = " ⚠️ breached" if el.get("state") == "ABOVE_PRICE" else ""
            M.append(
                f"| {mark} | **{el['label']}** | {rs(el['price'])} | {cr(el['value'])} "
                f"| {el['capital_share_pct']:.0f}% | {el['strength']} | {dist} "
                f"| {', '.join(el['dates'])}{broken} |"
            )
        M.append("")

    M.append("## Trade matrix")
    M.append("")
    if lv and lv.get("status") != "NO_DATA":
        M.append("| level | value |")
        M.append("|---|---|")
        M.append(f"| Conviction WAP | {rs(lv['conviction_wavg'])} |")
        M.append(f"| Accumulation range | {rs(lv['zone_low'])} → {rs(lv['zone_high'])} |")
        entry_tag = f" — {lv['target_level']}" if lv.get("target_level") else ""
        M.append(f"| **Entry** | **{rs(lv['entry_ref'])}**{entry_tag} |")
        stop_tag = f" (below {lv['defence_level']})" if lv.get("defence_level") else ""
        M.append(f"| Hard stop | {rs(lv['stop'])}{stop_tag} — {pct(lv['risk_pct'])} risk |")
        M.append(f"| Target 1 | {rs(lv['target1'])} — R:R {lv['reward_risk_t1']:.2f}:1 |")
        M.append(f"| Target 2 | {rs(lv['target2'])} — R:R {lv['reward_risk_t2']:.2f}:1 |")
        if lv.get("last_price"):
            M.append(f"| Price now | {rs(lv['last_price'])} — {lv['price_state']} |")
        if lv.get("reward_risk_now") is not None:
            M.append(f"| R:R if bought now | {lv['reward_risk_now']:.2f}:1 "
                     f"(risk {pct(lv.get('risk_pct_now'))}) |")
        if lv.get("position_shares"):
            M.append(f"| Suggested size | {qty(lv['position_shares'])} shares ({cr(lv['position_value'])}) |")
            M.append(f"| Loss if stopped | {cr(lv['loss_at_stop_inr'])} — "
                     f"{lv['loss_at_stop_pct_of_capital']:.2f}% of capital |")
    else:
        M.append("_No tradable levels._")
    M.append("")

    M.append("## Conviction accumulators")
    M.append("")
    if r.accumulators:
        M.append("| family | shares | value | weighted avg | sessions | transaction dates |")
        M.append("|---|---:|---:|---:|---:|---|")
        for a in r.accumulators:
            M.append(
                f"| {a['family']} | {int(a['quantity']):,} | {cr(a['value'])} | {rs(a['wavg'])} "
                f"| {a['sessions']} | {dates_label(a.get('dates'))} |"
            )
    else:
        M.append("_None._")
    M.append("")

    if r.tier_mix:
        M.append("## Buy-side mix by tier")
        M.append("")
        M.append("| tier | value | share | families |")
        M.append("|---|---:|---:|---|")
        for t in r.tier_mix:
            M.append(f"| {t['tier']} | {cr(t['value'])} | {t['pct']:.1f}% | {t['families']} |")
        M.append("")

    if sp:
        M.append("## Supply side")
        M.append("")
        M.append(f"- **Dominant seller:** {sp.get('description')}")
        M.append(f"- {sp.get('implication')}")
        if sp.get("overhang_risk"):
            M.append("- ⚠️ Residual overhang expected from this seller class.")
        M.append(f"- **Promoter check:** {sp.get('promoter_note')}")
        M.append("")

    ins = r.insider
    if ins and ins.get("verdict") != "NO_DATA":
        M.append("## Insider & promoter activity")
        M.append("")
        M.append(f"**{ins.get('verdict')}** — {ins.get('headline', '')}")
        M.append("")
        if ins.get("structural"):
            M.append("**Structural transfers** (off-market or scheme — no money crossed the market)")
            M.append("")
            M.append("| person | action | mode | shares | % of equity | date |")
            M.append("|---|---|---|---:|---:|---|")
            for e in ins["structural"]:
                M.append(f"| {e['person']} | {e['action']} | {e['mode']} "
                         f"| {int(e['quantity']):,} | {e['equity_pct']:.2f}% | {e['date']} |")
            M.append("")
        for label, key in (("Bought", "buyers"), ("Sold", "sellers"), ("Pledged", "pledges")):
            if ins.get(key):
                M.append(f"**{label}**")
                M.append("")
                M.append("| person | category | shares | value | dates |")
                M.append("|---|---|---:|---:|---|")
                for b in ins[key]:
                    M.append(f"| {b['person']} | {b['tier']} | {int(b['quantity']):,} "
                             f"| {cr(b['value'])} | {', '.join(b['dates'])} |")
                M.append("")
        for n in ins.get("notes", []):
            M.append(f"- {n}")
        M.append("")

    M.append("## Structural days")
    M.append("")
    for d in r.structural_days:
        M.append(f"### #{d['rank']} {d['label']} — {d['date']}")
        M.append(f"{d['label_note']}")
        M.append("")
        M.append(f"- Transferred **{int(d['transfer_qty']):,} shares** @ VWAP {rs(d['vwap'])} = **{cr(d['transfer_value'])}**")
        M.append(f"- Legs: buy {int(d['buy_qty']):,} / sell {int(d['sell_qty']):,}"
                 + (f" (asymmetry {d['leg_asymmetry_pct']:.0f}%, smaller leg used)" if d["leg_asymmetry_pct"] > 1 else ""))
        if d["top_sellers"]:
            M.append("- Sold by: " + ", ".join(f"{s['family']} `{s['tier']}`" for s in d["top_sellers"]))
        if d["top_buyers"]:
            M.append("- Bought by: " + ", ".join(f"{b['family']} `{b['tier']}`" for b in d["top_buyers"]))
        M.append("")

    M.append("## Data audit")
    M.append("")
    st = r.load_stats
    M.append(f"- {st.get('raw_rows', 0)} raw rows → {st.get('clean_rows', 0)} clean")
    M.append(f"- {st.get('duplicate_rows', 0)} duplicate exchange reports collapsed ({st.get('dedupe_ratio_pct', 0)}%)")
    for c in r.sanity:
        if c["severity"] != "INFO":
            M.append(f"- **{c['severity']}** — {c['message']}")
    M.append("")
    M.append("---")
    M.append("_Levels derive from CONVICTION-tier purchases only. Not investment advice._")
    return "\n".join(M)


# --------------------------------------------------------------------------- #
# html


_CSS = """
:root { color-scheme: dark; }
body { background:#0f1115; color:#e6e6e6; font:14px/1.55 -apple-system,BlinkMacSystemFont,"SF Mono",Menlo,monospace;
       margin:0; padding:32px; }
.wrap { max-width:1040px; margin:0 auto; }
h1 { font-size:22px; margin:0 0 4px; letter-spacing:.5px; }
h2 { font-size:15px; margin:28px 0 10px; text-transform:uppercase; letter-spacing:1.4px; color:#8fa3bf;
     border-bottom:1px solid #232833; padding-bottom:6px; }
h3 { font-size:14px; margin:18px 0 6px; color:#cfd8e3; }
.meta { color:#6b7787; font-size:12px; margin-bottom:18px; }
table { border-collapse:collapse; width:100%; margin:8px 0 16px; font-size:13px; }
th,td { text-align:left; padding:7px 10px; border-bottom:1px solid #1e232d; }
th { color:#8fa3bf; font-weight:600; text-transform:uppercase; font-size:11px; letter-spacing:.8px; }
td.num,th.num { text-align:right; font-variant-numeric:tabular-nums; }
.badge { display:inline-block; padding:5px 12px; border-radius:4px; font-weight:700; letter-spacing:1px; font-size:12px; }
.accept { background:#12341f; color:#5fd68a; border:1px solid #1e6b3c; }
.reject { background:#3a1518; color:#ff7a85; border:1px solid #7d2b32; }
.action { background:#12161d; border-left:3px solid #3d7dd8; padding:10px 14px; margin:10px 0; }
.wait   { background:#3a3116; color:#f0b429; border:1px solid #7d6420; }
.nodata { background:#23262d; color:#9aa4b2; border:1px solid #333a45; }
.warn { color:#f0b429; }
.err  { color:#ff7a85; }
.ok   { color:#5fd68a; }
ul { margin:6px 0 14px; padding-left:20px; }
li { margin:3px 0; }
.grade { font-size:28px; font-weight:700; }
.bar { background:#1b1f27; border-radius:3px; height:7px; overflow:hidden; width:120px; display:inline-block;
       vertical-align:middle; }
.bar > i { display:block; height:100%; background:linear-gradient(90deg,#3d7dd8,#5fd68a); }
footer { color:#5a6472; font-size:11px; margin-top:32px; border-top:1px solid #1e232d; padding-top:12px; }
"""


def _esc(text: Any) -> str:
    return (
        str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    )


def render_html(r: DeepDiveReport) -> str:
    lv, sc, sp = r.levels, r.score, r.supply
    H: list[str] = []
    H.append("<!doctype html><html><head><meta charset='utf-8'>")
    H.append(f"<title>{_esc(r.stock)} — institutional audit</title>")
    H.append(f"<style>{_CSS}</style></head><body><div class='wrap'>")
    H.append(f"<h1>{_esc(r.stock.upper())} — institutional audit</h1>")
    H.append(
        f"<div class='meta'>generated {r.generated_at} · engine v{r.code_version} · config {r.config_hash}"
        f" · window {r.window_start} → {r.window_end} · source {_esc(r.source_file)}</div>"
    )

    status = (lv or {}).get("status", "NO_DATA")
    cls = {"ACCEPT": "accept", "WAIT": "wait", "REJECT": "reject", "NO_DATA": "nodata"}[status]
    grade = sc.get("grade", "-") if sc else "-"
    total = sc.get("total", 0) if sc else 0
    H.append("<h2>Verdict</h2>")
    H.append(f"<p><span class='badge {cls}'>{status}</span> &nbsp; "
             f"<span class='grade'>{grade}</span> <span class='meta'>{total:.0f}/100 conviction</span></p>")
    if lv and lv.get("action"):
        H.append(f"<p class='action'>{_esc(lv['action'])}</p>")
    if lv and lv.get("reasons"):
        H.append("<ul>" + "".join(f"<li>{_esc(x)}</li>" for x in lv["reasons"]) + "</ul>")

    if lv and lv.get("entry_levels"):
        H.append("<h2>Institutional defence ladder</h2>"
                 "<table><tr><th></th><th>Level</th><th class='num'>Price</th>"
                 "<th class='num'>Capital</th><th class='num'>Share</th><th>Strength</th>"
                 "<th class='num'>vs now</th><th>Built on</th></tr>")
        for el in lv["entry_levels"]:
            mark = "&rarr;" if el["label"] == lv.get("target_level") else (
                "+" if el["label"] == lv.get("defence_level") else "")
            dist = "&mdash;" if missing(el.get("distance_pct")) else f"{el['distance_pct']:+.1f}%"
            klass = " class='warn'" if el.get("state") == "ABOVE_PRICE" else ""
            H.append(
                f"<tr{klass}><td>{mark}</td><td><b>{el['label']}</b></td>"
                f"<td class='num'>{rs(el['price'])}</td><td class='num'>{cr(el['value'])}</td>"
                f"<td class='num'>{el['capital_share_pct']:.0f}%</td><td>{el['strength']}</td>"
                f"<td class='num'>{dist}</td><td>{_esc(', '.join(el['dates']))}</td></tr>"
            )
        H.append("</table>")

    if lv and status != "NO_DATA":
        H.append("<h2>Trade matrix</h2><table><tr><th>Level</th><th class='num'>Value</th></tr>")
        rows = [
            ("Conviction WAP", rs(lv["conviction_wavg"])),
            ("Accumulation range", f"{rs(lv['zone_low'])} → {rs(lv['zone_high'])}"),
            ("Entry" + (f" ({lv['target_level']})" if lv.get("target_level") else ""),
             rs(lv["entry_ref"])),
            ("Hard stop" + (f" (below {lv['defence_level']})" if lv.get("defence_level") else ""),
             f"{rs(lv['stop'])} ({pct(lv['risk_pct'])})"),
            ("Target 1", f"{rs(lv['target1'])} — R:R {lv['reward_risk_t1']:.2f}:1"),
            ("Target 2", f"{rs(lv['target2'])} — R:R {lv['reward_risk_t2']:.2f}:1"),
        ]
        if lv.get("last_price"):
            rows.append(("Price now", f"{rs(lv['last_price'])} — {lv['price_state']}"))
        if lv.get("reward_risk_now") is not None:
            rows.append(("R:R if bought now",
                         f"{lv['reward_risk_now']:.2f}:1 (risk {pct(lv.get('risk_pct_now'))})"))
        if lv.get("position_shares"):
            rows.append(("Suggested size", f"{qty(lv['position_shares'])} shares ({cr(lv['position_value'])})"))
            rows.append(("Loss if stopped",
                         f"{cr(lv['loss_at_stop_inr'])} — {lv['loss_at_stop_pct_of_capital']:.2f}% of capital"))
        for k, v in rows:
            H.append(f"<tr><td>{k}</td><td class='num'>{_esc(v)}</td></tr>")
        H.append("</table>")

    if sc and sc.get("components"):
        H.append("<h2>Conviction score</h2><table><tr><th>Component</th><th class='num'>Points</th>"
                 "<th></th><th>Detail</th></tr>")
        for c in sc["components"]:
            width = (c["points"] / c["max_points"] * 100) if c["max_points"] else 0
            H.append(
                f"<tr><td>{_esc(c['name'])}</td><td class='num'>{c['points']:.1f}/{c['max_points']:.0f}</td>"
                f"<td><span class='bar'><i style='width:{width:.0f}%'></i></span></td>"
                f"<td>{_esc(c['detail'])}</td></tr>"
            )
        H.append("</table>")

    if r.accumulators:
        H.append("<h2>Conviction accumulators</h2><table>"
                 "<tr><th>Family</th><th class='num'>Shares</th><th class='num'>Value</th>"
                 "<th class='num'>Weighted avg</th><th class='num'>Sessions</th>"
                 "<th>Transaction dates</th></tr>")
        for a in r.accumulators:
            H.append(
                f"<tr><td>{_esc(a['family'])}</td><td class='num'>{int(a['quantity']):,}</td>"
                f"<td class='num'>{cr(a['value'])}</td><td class='num'>{rs(a['wavg'])}</td>"
                f"<td class='num'>{a['sessions']}</td>"
                f"<td>{_esc(dates_label(a.get('dates')))}</td></tr>"
            )
        H.append("</table>")

    if r.tier_mix:
        H.append("<h2>Buy-side mix by tier</h2><table><tr><th>Tier</th><th class='num'>Value</th>"
                 "<th class='num'>Share</th><th>Families</th></tr>")
        for t in r.tier_mix:
            H.append(f"<tr><td>{_esc(t['tier'])}</td><td class='num'>{cr(t['value'])}</td>"
                     f"<td class='num'>{t['pct']:.1f}%</td><td>{_esc(t['families'])}</td></tr>")
        H.append("</table>")

    if sp:
        H.append("<h2>Supply side</h2><ul>")
        H.append(f"<li><b>Dominant seller:</b> {_esc(sp.get('description'))}</li>")
        H.append(f"<li>{_esc(sp.get('implication'))}</li>")
        if sp.get("overhang_risk"):
            H.append("<li class='warn'>Residual overhang expected from this seller class.</li>")
        H.append(f"<li><b>Promoter check:</b> {_esc(sp.get('promoter_note'))}</li></ul>")

    ins = r.insider
    if ins and ins.get("verdict") != "NO_DATA":
        H.append("<h2>Insider &amp; promoter activity</h2>")
        H.append(f"<p><b>{_esc(ins.get('verdict'))}</b> — {_esc(ins.get('headline', ''))}</p>")
        for label, key in (("Bought", "buyers"), ("Sold", "sellers"), ("Pledged", "pledges")):
            if not ins.get(key):
                continue
            H.append(f"<h3>{label}</h3><table><tr><th>Person</th><th>Category</th>"
                     "<th class='num'>Shares</th><th class='num'>Value</th><th>Dates</th></tr>")
            for b in ins[key]:
                H.append(f"<tr><td>{_esc(b['person'])}</td><td>{_esc(b['tier'])}</td>"
                         f"<td class='num'>{int(b['quantity']):,}</td>"
                         f"<td class='num'>{cr(b['value'])}</td>"
                         f"<td>{_esc(', '.join(b['dates']))}</td></tr>")
            H.append("</table>")
        if ins.get("notes"):
            H.append("<ul>" + "".join(f"<li>{_esc(n)}</li>" for n in ins["notes"]) + "</ul>")

    if r.structural_days:
        H.append("<h2>Structural days</h2>")
        for d in r.structural_days:
            H.append(f"<h3>#{d['rank']} {_esc(d['label'])} — {d['date']}</h3><ul>")
            H.append(f"<li>{_esc(d['label_note'])}</li>")
            H.append(f"<li>Transferred <b>{int(d['transfer_qty']):,}</b> shares @ VWAP {rs(d['vwap'])} "
                     f"= <b>{cr(d['transfer_value'])}</b></li>")
            H.append(f"<li>Legs: buy {int(d['buy_qty']):,} / sell {int(d['sell_qty']):,}"
                     + (f" (asymmetry {d['leg_asymmetry_pct']:.0f}%)" if d["leg_asymmetry_pct"] > 1 else "") + "</li>")
            if d["top_sellers"]:
                H.append("<li>Sold by: " + _esc(", ".join(f"{s['family']} [{s['tier']}]" for s in d["top_sellers"])) + "</li>")
            if d["top_buyers"]:
                H.append("<li>Bought by: " + _esc(", ".join(f"{b['family']} [{b['tier']}]" for b in d["top_buyers"])) + "</li>")
            H.append("</ul>")

    H.append("<h2>Data audit</h2><ul>")
    st = r.load_stats
    H.append(f"<li>{st.get('raw_rows', 0)} raw rows → {st.get('clean_rows', 0)} clean</li>")
    H.append(f"<li>{st.get('duplicate_rows', 0)} duplicate exchange reports collapsed "
             f"({st.get('dedupe_ratio_pct', 0)}%)</li>")
    for c in r.sanity:
        klass = {"WARN": "warn", "ERROR": "err"}.get(c["severity"], "ok")
        H.append(f"<li class='{klass}'>{c['severity']} — {_esc(c['message'])}</li>")
    H.append("</ul>")

    H.append("<footer>Levels derive from CONVICTION-tier purchases only. "
             "Agency/ODI desks, hedge funds and PE exits are excluded by design. Not investment advice.</footer>")
    H.append("</div></body></html>")
    return "\n".join(H)


# --------------------------------------------------------------------------- #


def _ci(block: dict, unit: str = "%") -> str:
    """A mean with its interval, or a clear statement that it is inconclusive."""
    if not block or missing(block.get("mean")):
        return "—"
    txt = f"{block['mean']:+.2f}{unit} (95% CI {block['lo']:+.2f} to {block['hi']:+.2f})"
    if block.get("lo", 0) <= 0 <= block.get("hi", 0):
        txt += "  ← straddles zero"
    return txt


def render_simulation(result, summary: dict, conf: dict, control: dict,
                      eq: dict, cfg) -> str:
    """The strategy simulation report.

    Ordered so the caveats cannot be skipped: the funnel and the sample size
    come before the expectancy, because a headline number from nine trades is
    worse than no number at all.
    """
    L: list[str] = []
    L.append("# Strategy simulation")
    L.append("")
    L.append(f"`generated {datetime.now():%Y-%m-%d %H:%M:%S}` · `engine v{CODE_VERSION}` · "
             f"`config {cfg.fingerprint}`")
    L.append("")
    L.append("Trades the pipeline's own verdict point-in-time: a resting limit at the "
             "institutional rung, managed to the stop, the target or the clock, net of costs.")
    L.append("")

    floor = int(cfg.get("simulate.min_report_n", 10))
    n = summary.get("n", 0)
    if n < floor:
        L.append(f"> **Not enough evidence.** {n} filled trade(s) against a {floor}-trade floor. "
                 "Everything below shows that the machinery runs; none of it supports a "
                 "conclusion about whether the strategy works.")
        L.append("")

    # --- funnel --------------------------------------------------------------
    f = result.funnel
    L.append("## Funnel")
    L.append("")
    L.append("| stage | n |")
    L.append("|---|---:|")
    for key, label in (
        ("candidates", "conviction events at or above the value floor"),
        ("with_prices", "with usable point-in-time price history"),
        ("tradeable_verdict", "verdict was tradeable"),
        ("filled", "limit filled inside the window"),
        ("expired", "limit expired unfilled"),
        ("open", "still open / insufficient forward bars"),
        ("void", "voided by a corporate action"),
    ):
        if key in f:
            L.append(f"| {label} | {f[key]} |")
    L.append("")
    if result.verdicts:
        L.append("Verdicts: " + ", ".join(f"{k} {v}" for k, v in sorted(result.verdicts.items())))
        L.append("")
    if any(result.skipped.values()):
        L.append("Skipped: " + ", ".join(f"{k}={v}" for k, v in result.skipped.items() if v))
        L.append("")

    if not n:
        L.extend(["_" + note + "_" for note in result.notes])
        return "\n".join(L)

    # --- headline ------------------------------------------------------------
    L.append("## Expectancy")
    L.append("")
    L.append(f"- Net expectancy per trade: **{_ci(conf.get('pct', {}))}**")
    L.append(f"- Net expectancy in R: **{_ci(conf.get('r', {}), unit='R')}**")
    L.append(f"- Win rate: {summary['win_rate_pct']:.0f}%  ·  "
             f"avg win {summary['avg_win_pct']:+.2f}%  ·  avg loss {summary['avg_loss_pct']:+.2f}%")
    pf = summary.get("profit_factor", float("nan"))
    L.append(f"- Profit factor: {pf:.2f}" if math.isfinite(pf) else "- Profit factor: no losers")
    L.append(f"- Median hold: {summary['median_hold_days']:.0f} trading days")
    L.append(f"- Trades: {summary['n']} across {summary['stocks']} stock(s)")
    L.append("")
    ci = conf.get("pct", {})
    if ci and ci.get("groups", 0) < 10:
        L.append(f"_The interval resamples {ci['groups']} distinct stock(s), not "
                 f"{ci['n']} trades. With this few clusters it is wide for a reason._")
        L.append("")

    # --- costs ---------------------------------------------------------------
    L.append("## What costs took")
    L.append("")
    L.append(f"- Gross expectancy: {summary['gross_expectancy_pct']:+.2f}% per trade")
    L.append(f"- Net expectancy: {summary['expectancy_pct']:+.2f}% per trade")
    L.append(f"- Drag: **{summary.get('cost_drag_pct_per_trade', float('nan')):.2f}% per trade** "
             f"({cr(summary['total_costs_inr'])} total on {cr(summary['total_gross_inr'])} gross)")
    L.append("")

    # --- control -------------------------------------------------------------
    L.append("## Against a random-date control")
    L.append("")
    if control:
        L.append(f"- Signal dates: {control['real_pct']:+.2f}% per trade")
        L.append(f"- Random dates, same geometry: {control['control_pct']:+.2f}% "
                 f"per trade (n={control['control_n']})")
        L.append(f"- Difference: **{control['diff_pct']:+.2f}%** "
                 f"(95% CI {control['lo']:+.2f} to {control['hi']:+.2f})")
        L.append("")
        if control["lo"] <= 0:
            L.append("**The signal has not been shown to beat a random date.** The interval on "
                     "the difference includes zero, so the returns above are consistent with "
                     "the trade geometry rather than the bulk-deal information.")
        else:
            L.append("The signal beats the control at 95% confidence — the conviction block, "
                     "not the stop/target geometry, is doing the work.")
    else:
        L.append("Not run — too few filled trades on either side to compare.")
    L.append("")

    # --- portfolio -----------------------------------------------------------
    if eq:
        L.append("## Sequential capital replay")
        L.append("")
        L.append(f"- {cr(eq['start_capital'])} -> {cr(eq['end_equity'])} "
                 f"({eq['return_pct']:+.1f}%)")
        L.append(f"- Max drawdown: {eq['max_drawdown_pct']:.1f}%")
        L.append(f"- Longest losing streak: {eq['longest_losing_streak']} trades")
        L.append(f"- Taken {eq['taken']}, skipped {eq['skipped_no_capital']} for want of capital")
        L.append("")

    # --- exits ---------------------------------------------------------------
    L.append("## How trades ended")
    L.append("")
    L.append("| reason | n |")
    L.append("|---|---:|")
    for reason, count in sorted(summary["exit_reasons"].items(), key=lambda kv: -kv[1]):
        L.append(f"| {reason} | {count} |")
    L.append("")

    # --- where the stop came from -------------------------------------------
    filled = result.trades[result.trades["status"] == "FILLED"]
    if not filled.empty and "has_defence" in filled.columns:
        flat = int((~filled["has_defence"].astype(bool)).sum())
        buffer_pct = float(cfg.get("levels.stop_buffer_pct", 2.0))
        L.append("## Where the stop came from")
        L.append("")
        L.append("| stop source | n |")
        L.append("|---|---:|")
        L.append(f"| a deeper institutional shelf | {len(filled) - flat} |")
        L.append(f"| flat {buffer_pct}% buffer (ladder had one level only) | {flat} |")
        L.append("")
        L.append(f"Median risk to the stop: **{filled['risk_pct'].median():.2f}%**  ·  "
                 f"median holding period: **{summary['median_hold_days']:.0f} trading days**")
        L.append("")
        if flat and flat / len(filled) > 0.5:
            L.append(
                f"> **The stop is mostly not a measured level.** In {flat} of {len(filled)} "
                f"trades the ladder found only one institutional cost base, so there was no "
                f"deeper shelf to place the stop under and `levels.stop_buffer_pct` "
                f"({buffer_pct}%) was used instead. A {buffer_pct}% stop is inside the daily "
                "range of most of these stocks, which is why so many trades end within days "
                "of entry. Note also that a flat stop against a flat target makes the "
                "reward/risk gate arithmetically constant — it cannot reject anything it "
                "would otherwise have caught."
            )
            L.append("")

    # --- limitations ---------------------------------------------------------
    L.append("## Limitations")
    L.append("")
    total = f.get("candidates", 0) or 1
    unresolved = len(result.unresolved)
    L.append(f"- **Sample.** {summary['n']} trades across {summary['stocks']} stocks. "
             f"Intervals resample stocks, so the effective sample is the stock count.")
    L.append(f"- **Coverage.** {result.skipped.get('no_symbol', 0)} event(s) had no resolvable "
             f"ticker and {result.skipped.get('no_prices', 0)} had no price history "
             f"({(result.skipped.get('no_symbol', 0) + result.skipped.get('no_prices', 0)) / total * 100:.0f}% "
             "of candidates).")
    if unresolved:
        L.append(f"- **Survivorship.** Unresolved names skew toward the delisted, renamed and "
                 f"acquired — i.e. disproportionately bad outcomes. Their absence biases every "
                 f"figure above *upward*. Unresolved: "
                 f"{', '.join(sorted(result.unresolved)[:8])}"
                 + (" …" if unresolved > 8 else ""))
    L.append("- **Intrabar.** Where one bar's range covered both stop and target, the stop was "
             "taken. Real fills may have been better; they cannot have been reliably worse.")
    L.append(f"- **Slippage** is assumed at {cfg.get('costs.slippage_pct')}% per leg. It is an "
             "assumption, not a measurement, and the result is sensitive to it.")
    L.append("")
    for note in result.notes:
        L.append(f"_{note}_")
    return "\n".join(L)


def write_report(r: DeepDiveReport, out_dir: Path, formats: list[str], stem: str) -> list[Path]:
    out_dir = ensure_dir(out_dir)
    written: list[Path] = []
    renderers = {
        "txt": (render_txt, ".txt"),
        "md": (render_md, ".md"),
        "html": (render_html, ".html"),
    }
    for fmt in formats:
        if fmt == "json":
            p = out_dir / f"{stem}.json"
            p.write_text(json.dumps(r.as_dict(), indent=2, default=str), encoding="utf-8")
            written.append(p)
        elif fmt in renderers:
            fn, ext = renderers[fmt]
            p = out_dir / f"{stem}{ext}"
            p.write_text(fn(r), encoding="utf-8")
            written.append(p)
    return written
