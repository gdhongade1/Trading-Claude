/**
 * Every appearance of one name.
 *
 * The question a latest-only board cannot answer: a symbol on four consecutive
 * ticks is building, one that appeared once qualified on a bar that has since
 * been taken back. Clicking a row opens this.
 */

import { useEffect, useState } from "react";
import type { HistoryRow } from "./api";
import { fetchHistory } from "./api";

export function HistoryPanel({ symbol, onClose }: { symbol: string; onClose: () => void }) {
  const [rows, setRows] = useState<HistoryRow[] | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    setRows(null);
    fetchHistory(symbol)
      .then((r) => setRows(r.rows))
      .catch((e) => setError(String(e)));
  }, [symbol]);

  return (
    <aside className="drawer">
      <header>
        <h3>{symbol}</h3>
        <button onClick={onClose} aria-label="close">
          ×
        </button>
      </header>

      {error && <p className="error">{error}</p>}
      {!rows && !error && <p className="empty">Loading…</p>}
      {rows?.length === 0 && <p className="empty">Never listed.</p>}

      {rows && rows.length > 0 && (
        <>
          <p className="meta">
            {rows.length} appearance{rows.length === 1 ? "" : "s"}
          </p>
          <table>
            <thead>
              <tr>
                <th>When</th>
                <th>Scanner</th>
                <th className="n">Close</th>
                <th className="n">Clear by</th>
                <th>Bar</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r, i) => (
                <tr key={`${r.fired_at}-${r.scanner_id}-${i}`}>
                  <td>{new Date(r.fired_at).toLocaleString("en-IN", {
                    dateStyle: "short",
                    timeStyle: "short",
                  })}</td>
                  <td>{r.scanner_id}</td>
                  <td className="n">{r.close.toFixed(2)}</td>
                  <td className="n">{r.distance_pct.toFixed(2)}%</td>
                  {/* Which candle, every time — the same rule as the board. */}
                  <td className={r.bar_label.includes("forming") ? "forming" : ""}>
                    {r.bar_label}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
    </aside>
  );
}
