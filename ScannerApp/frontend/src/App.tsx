/**
 * One board per timeframe, one tab per side.
 *
 * ### Why the sides are tabs and not columns
 *
 * Side by side they competed for the same screen and neither fitted: twelve
 * panels of up to fifty rows each. In practice you are looking for longs or
 * for shorts, not both at once, so the choice belongs in the navigation. The
 * narrow CPR and squeeze panels get a third tab because they are neither - a
 * narrow CPR is narrow whichever way you mean to trade it, and listing them
 * under both sides double-counted the names.
 *
 * ### The bar banner is not decoration
 *
 * Reading the wrong candle is this toolchain's most expensive failure: the
 * arithmetic is right, the bar is wrong, and nothing raises. So every panel
 * states which candle it was computed from and whether that candle had closed,
 * and when the newest tick found no data the banner says so *and* names the
 * earlier run the rows belong to. The UI is never allowed to present a stale
 * board under a fresh timestamp.
 *
 * ### Rows are ordered by distance to the binding barrier
 *
 * A name 0.2% above its weekly TC and one 8% above it are different
 * propositions. `swing.py` already computes which level binds, so the row shows
 * it by name.
 */

import { useCallback, useEffect, useState } from "react";
import type { Board, ScannerPanel, Timeframe } from "./api";
import { fetchBoard, runNow } from "./api";

// "forex" is a board, not an interval. Its bars are 5m while the schedule is
// being proven and 60m in production, so naming the tab after either would be
// wrong half the time - the board states its own bar below the tabs.
const TIMEFRAMES: Timeframe[] = ["hourly", "daily", "weekly", "forex"];

// The order the side tabs appear in. "neutral" holds the direction-free panels
// - narrow CPR and squeeze - and its tab is hidden on a board that has none:
// the forex board carries two scanners and neither is one of these, so it must
// not grow an empty tab.
type Side = "bullish" | "bearish" | "neutral";
const SIDES: Side[] = ["bullish", "bearish", "neutral"];
const SIDE_LABELS: Record<Side, string> = {
  bullish: "Bullish",
  bearish: "Bearish",
  neutral: "Narrow CPR",
};

/**
 * The third tab names what is actually under it.
 *
 * A fixed "Narrow CPR" would overclaim on the weekly board, which carries a
 * squeeze and no narrow CPR panel — the same class of mislabelling the narrow
 * CPR fix was about, and not worth reintroducing in the navigation.
 */
function sideLabel(side: Side, panels: ScannerPanel[]): string {
  if (side !== "neutral") return SIDE_LABELS[side];
  const narrow = panels.some((p) => p.narrow_cpr);
  const squeeze = panels.some((p) => p.squeeze_cpr);
  if (narrow && squeeze) return "Narrow CPR & squeeze";
  return narrow || !squeeze ? "Narrow CPR" : "Squeeze";
}

// Scheduled ticks are five minutes apart at the closest, so polling once a
// minute is plenty to pick one up without hammering a scan that takes 30s.
const POLL_MS = 60_000;

export default function App() {
  const [timeframe, setTimeframe] = useState<Timeframe>("hourly");
  // Empty until the first board arrives, which carries both the options and
  // the configured default. Asking the server rather than hardcoding the tiers
  // keeps CPR's universe.yaml the single definition of what exists.
  const [universe, setUniverse] = useState<string>("");
  const [board, setBoard] = useState<Board | null>(null);
  const [error, setError] = useState<string>("");
  const [busy, setBusy] = useState(false);
  const [side, setSide] = useState<Side>("bullish");

  const load = useCallback(async (tf: Timeframe, uni: string) => {
    try {
      const next = await fetchBoard(tf, uni || undefined);
      setBoard(next);
      // Adopt the server's default on first load, so the buttons agree with
      // the rows from the start rather than after a second fetch.
      if (!uni && next.universe) setUniverse(next.universe);
      setError("");
    } catch (e) {
      setError(String(e));
    }
  }, []);

  useEffect(() => {
    void load(timeframe, universe);
    const id = setInterval(() => void load(timeframe, universe), POLL_MS);
    return () => clearInterval(id);
  }, [timeframe, universe, load]);

  async function fireTick() {
    setBusy(true);
    try {
      await runNow(timeframe);
      await load(timeframe, universe);
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }

  const panels = board?.scanners ?? [];
  // Counted per side so the tabs can carry their row totals, and so a side
  // with no panels at all on this board does not get a tab.
  const bySide = (s: Side) => panels.filter((p) => p.side === s);
  const available = SIDES.filter((s) => bySide(s).length > 0);
  // Switching to a board that has no panels for the chosen side would render
  // an empty page under a tab that is not there. Fall back to the first side
  // the board does have.
  const shown: Side = available.includes(side) ? side : (available[0] ?? "bullish");
  const chosen = bySide(shown);

  return (
    <div className="app">
      <header>
        <h1>Scanner</h1>
        <nav>
          {TIMEFRAMES.map((tf) => (
            <button
              key={tf}
              className={tf === timeframe ? "tab on" : "tab"}
              onClick={() => setTimeframe(tf)}
            >
              {tf}
            </button>
          ))}
        </nav>
        <button className="run" onClick={fireTick} disabled={busy}>
          {busy ? "scanning…" : "run now"}
        </button>
      </header>

      {board && board.universes.length > 0 && (
        <UniverseFilter board={board} chosen={universe}
                        onPick={setUniverse} />
      )}

      {error && <div className="banner error">{error}</div>}
      {board && <BarBanner board={board} />}
      {board?.universe_notes.map((note) => (
        <div key={note} className="banner warn">{note}</div>
      ))}

      {board && available.length > 1 && (
        <nav className="sides">
          {available.map((s) => (
            <button
              key={s}
              className={`tab side-${s}${s === shown ? " on" : ""}`}
              onClick={() => setSide(s)}
            >
              {sideLabel(s, bySide(s))}
              <span className="tally">
                {bySide(s).reduce((n, p) => n + p.hits.length, 0)}
              </span>
            </button>
          ))}
        </nav>
      )}

      <main>
        {chosen.map((p) => (
          <Panel key={p.id} panel={p} />
        ))}
        {board && chosen.length === 0 && (
          <p className="empty">No scanners on this board.</p>
        )}
      </main>
    </div>
  );
}

const UNIVERSE_NAMES: Record<string, string> = {
  fno: "F&O",
  nifty50: "Nifty 50",
  nifty100: "Nifty 100",
  nifty200: "Nifty 200",
  nifty500: "Nifty 500",
};

/**
 * Which slice of the scanned names the rows are filtered to.
 *
 * Switching costs a database read, not a rescan: the board scans the union of
 * these every tick and filters by membership when it is read. So the count
 * beside each button is the honest denominator — a one-row Nifty 50 panel
 * means one of fifty qualified, not that the scan nearly missed.
 */
function UniverseFilter(
  { board, chosen, onPick }:
  { board: Board; chosen: string; onPick: (u: string) => void },
) {
  const current = chosen || board.universe || "";
  return (
    <nav className="universes">
      <span className="label">Universe</span>
      {board.universes.map((u) => (
        <button
          key={u}
          className={u === current ? "tab on" : "tab"}
          onClick={() => onPick(u)}
        >
          {UNIVERSE_NAMES[u] ?? u}
        </button>
      ))}
      <span className="note">
        {board.universe_size} of {board.scanned_universe} scanned
      </span>
    </nav>
  );
}

/** Which candle the board was computed from, and whether it is current. */
function BarBanner({ board }: { board: Board }) {
  const { checked, showing, stale } = board;

  if (!checked && !showing) {
    return <div className="banner idle">No scan recorded yet for this timeframe.</div>;
  }

  const bars = Object.entries(showing?.bar_labels ?? {});

  return (
    <div className={stale ? "banner stale" : "banner ok"}>
      <div className="line">
        <strong>Checked</strong> {fmt(checked?.fired_at)} — {checked?.status}
        {checked?.note && <span className="note"> ({checked.note})</span>}
      </div>
      {(showing?.warnings ?? []).map((w) => (
        <div key={w} className="line warn">
          ⚠ {w}
        </div>
      ))}
      {stale && showing && (
        <div className="line warn">
          The newest tick found no data. The rows below are from{" "}
          <strong>{fmt(showing.fired_at)}</strong>, not from now.
        </div>
      )}
      {bars.length > 0 && (
        <div className="line bars">
          {bars.map(([mode, label]) => (
            <span key={mode} className={label.includes("forming") ? "bar forming" : "bar closed"}>
              {mode.replace(/_/g, " ")}: {label}
            </span>
          ))}
        </div>
      )}
      {showing && (
        <div className="line meta">
          {showing.scanned} symbols scanned · {showing.hits} hits
        </div>
      )}
    </div>
  );
}

function Panel({ panel }: { panel: ScannerPanel }) {
  return (
    <article className="panel">
      <header>
        <h3>
          {panel.label}
          {panel.mode === "about_to_close" && <span className="pill forming">forming bar</span>}
        </h3>
        <span className="count">{panel.hits.length}</span>
      </header>
      <div className="conditions">{describe(panel)}</div>
      {panel.hits.length === 0 ? (
        <p className="empty">Nothing qualified.</p>
      ) : (
        <table>
          <thead>
            <tr>
              <th>Symbol</th>
              <th className="n">Close</th>
              <th>{panel.hits[0]?.metric_name === "clear by"
                ? "Binding level"
                : "Level"}</th>
              <th className="n">Value</th>
              {/* The header comes from the data: a narrow-CPR panel reports a
                  width and a squeeze panel a spread, and labelling either
                  "clear by" would invite reading it as a breakout distance. */}
              <th className="n">{metricHeader(panel)}</th>
            </tr>
          </thead>
          <tbody>
            {panel.hits.map((h) => (
              <tr key={h.symbol}>
                <td className="sym">{h.symbol}</td>
                <td className="n">{h.close.toFixed(2)}</td>
                <td>{h.barrier_name}</td>
                <td className="n">{h.barrier.toFixed(2)}</td>
                <td className="n near">{h.distance_pct.toFixed(2)}%</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </article>
  );
}

/** The scanner's conditions in words, so the panel is self-describing. */
function describe(p: ScannerPanel): string {
  const parts: string[] = [];
  if (p.above_cprs.length) parts.push(`above ${p.above_cprs.map(cprName).join(", ")} CPR`);
  if (p.below_cprs.length) parts.push(`below ${p.below_cprs.map(cprName).join(", ")} CPR`);
  if (p.short_of_cprs.length)
    parts.push(`short of the ${p.short_of_cprs.map(cprName).join(", ")} CPR`);
  if (p.narrow_cpr) {
    parts.push(`${cprName(p.narrow_cpr)} CPR width ≤ ${p.max_width_pct}%`);
    // Never omitted when set. A narrow CPR is (2/3)|close − range midpoint|, so
    // on its own it says where the close landed and nothing about how wide the
    // period was; without this clause the panel claims more than it checks.
    if (p.max_range_rank < 1)
      parts.push(
        `and that ${cprName(p.narrow_cpr)}'s range in the narrowest ` +
        `${Math.round(p.max_range_rank * 100)}% of its last 20`);
  }
  if (p.squeeze_cpr)
    parts.push(`${cprName(p.squeeze_cpr)} CPR + SMAs within ${p.max_cluster_pct}%, price inside`);
  if (p.above_smas.length) parts.push(`above ${p.above_smas.join("/")} SMA`);
  if (p.below_smas.length) parts.push(`below ${p.below_smas.join("/")} SMA`);
  // Last, and never omitted: these are what separate the swing-breakout and
  // LL CRC panels from the full-stack one, which shares every condition above.
  if (p.swing_breakout) {
    parts.push("breaks the last swing high");
    if (p.min_body_frac > 0)
      parts.push(`marubozu body ≥ ${Math.round(p.min_body_frac * 100)}% of range`);
  }
  if (p.llcrc === "triggered")
    parts.push("lower low → closed through its high → retested → closed through again");
  if (p.llcrc === "armed")
    parts.push("lower low → closed through its high → retested, awaiting the close through");
  // Said out loud for the same reason the freshness clause is: these halve the
  // reclaim lists, and a reader who can see a name retested its level would
  // otherwise read its absence as a fault.
  if (p.llcrc && p.min_breach_pct > 0)
    parts.push(`clearing that high by ≥ ${p.min_breach_pct}%`);
  if (p.llcrc && p.require_ll_upper_wick)
    parts.push("on a candle that traded above its own open");
  // Said out loud, because its effect is invisible: it halves these lists, and
  // without the clause a name the reader knows is above its stack reads as a
  // bug rather than as old news. Only the dated panels say it - the coils and
  // the setups that date their own break carry a negative value.
  if (p.fresh_sessions === 0) parts.push("crossed in this session");
  else if (p.fresh_sessions > 0)
    parts.push(`crossed within ${p.fresh_sessions + 1} sessions`);
  return parts.join(" · ");
}

/** The metric column's header, taken from the rows rather than assumed. */
function metricHeader(p: ScannerPanel): string {
  const name = p.hits[0]?.metric_name;
  if (name === "width") return "Width";
  if (name === "spread") return "Spread";
  if (name === "room to") return "Room to";
  if (p.narrow_cpr) return "Width";
  if (p.squeeze_cpr) return "Spread";
  return "Clear by";
}

const CPR_NAMES: Record<string, string> = { "1d": "daily", "1wk": "weekly", "1mo": "monthly" };
const cprName = (i: string) => CPR_NAMES[i] ?? i;

function fmt(iso?: string): string {
  if (!iso) return "—";
  const d = new Date(iso);
  return Number.isNaN(d.getTime())
    ? iso
    : d.toLocaleString("en-IN", { dateStyle: "medium", timeStyle: "short" });
}
