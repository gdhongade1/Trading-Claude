/**
 * One board per timeframe, bullish and bearish side by side.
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
import { HistoryPanel } from "./History";

// "forex" is a board, not an interval. Its bars are 5m while the schedule is
// being proven and 60m in production, so naming the tab after either would be
// wrong half the time - the board states its own bar below the tabs.
const TIMEFRAMES: Timeframe[] = ["hourly", "daily", "weekly", "forex"];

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
  const [symbol, setSymbol] = useState<string | null>(null);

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
  const longs = panels.filter((p) => p.side === "bullish");
  const shorts = panels.filter((p) => p.side === "bearish");
  const neutral = panels.filter((p) => p.side === "neutral");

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

      <main>
        <section>
          <h2 className="long">Bullish</h2>
          {longs.map((p) => (
            <Panel key={p.id} panel={p} onPick={setSymbol} />
          ))}
        </section>
        <section>
          <h2 className="short">Bearish</h2>
          {shorts.map((p) => (
            <Panel key={p.id} panel={p} onPick={setSymbol} />
          ))}
        </section>
        {neutral.length > 0 && (
          <section>
            {/* Once, not mirrored per side: a narrow range is narrow and a
                cluster is tight whichever way you mean to trade it. Listing
                these under both headings would double-count the names. */}
            <h2 className="neutral">Coiled &mdash; direction-free</h2>
            {neutral.map((p) => (
              <Panel key={p.id} panel={p} onPick={setSymbol} />
            ))}
          </section>
        )}
      </main>

      {symbol && <HistoryPanel symbol={symbol} onClose={() => setSymbol(null)} />}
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

function Panel({ panel, onPick }: { panel: ScannerPanel; onPick: (s: string) => void }) {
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
              <tr key={h.symbol} onClick={() => onPick(h.symbol)}>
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
  if (p.narrow_cpr) parts.push(`${cprName(p.narrow_cpr)} CPR width ≤ ${p.max_width_pct}%`);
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
