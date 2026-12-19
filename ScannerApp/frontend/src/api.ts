// The shapes the backend sends. Kept in one file so a response change breaks
// the build rather than rendering `undefined` into a watchlist.

export type Timeframe = "hourly" | "daily" | "weekly" | "forex";

export interface Row {
  symbol: string;
  close: number;
  barrier: number;
  barrier_name: string;
  distance_pct: number;
  /** What `distance_pct` means for THIS row: "clear by" (% past the binding
   *  level), "width" (the CPR's range), "spread" (the level cluster's span) or
   *  "room to" (a level still ahead). Smallest is most interesting in every
   *  case, which is why one ascending sort serves all of them — but they are
   *  not the same quantity, so the name travels with the number. */
  metric_name: string;
  /** Which candle produced this row, e.g. "2026-12-18 12:15 (closed)". */
  bar: string;
}

export interface ScannerPanel {
  id: string;
  timeframe: Timeframe;
  side: "bullish" | "bearish" | "neutral";
  label: string;
  group: string;
  mode: "closed" | "about_to_close";
  above_cprs: string[];
  below_cprs: string[];
  /** CPRs price has NOT yet cleared — the levels still ahead of the trade. */
  short_of_cprs: string[];
  above_smas: number[];
  below_smas: number[];
  narrow_cpr: string;
  max_width_pct: number;
  squeeze_cpr: string;
  max_cluster_pct: number;
  swing_breakout: boolean;
  min_body_frac: number;
  hits: Row[];
}

export interface RunInfo {
  id: number;
  timeframe: string;
  fired_at: string;
  status: "ok" | "no_new_data" | "not_trading_day" | "error";
  note: string;
  bar_labels: Record<string, string>;
  /** Problems with the INPUT that did not stop the scan — e.g. a gap in the
   *  settled history, over which every average spans the wrong window. */
  warnings: string[];
  scanned: number;
  hits: number;
}

export interface Board {
  timeframe: Timeframe;
  /** The most recent tick, whatever came of it. */
  checked: RunInfo | null;
  /** The run the rows below actually belong to. */
  showing: RunInfo | null;
  /** True when `checked` found nothing and `showing` is an earlier run. */
  stale: boolean;
  scanners: ScannerPanel[];
}

async function get<T>(path: string): Promise<T> {
  const res = await fetch(path);
  if (!res.ok) {
    const detail = await res.text().catch(() => "");
    throw new Error(`${res.status} ${res.statusText}${detail ? `: ${detail}` : ""}`);
  }
  return res.json() as Promise<T>;
}

export const fetchBoard = (tf: Timeframe) =>
  get<Board>(`/api/scans/latest?timeframe=${tf}`);

export const fetchHealth = () => get<Record<string, unknown>>("/api/health");

export const fetchHistory = (symbol: string) =>
  get<{ symbol: string; appearances: number; rows: HistoryRow[] }>(
    `/api/scans/history?symbol=${encodeURIComponent(symbol)}`,
  );

export interface HistoryRow {
  scanner_id: string;
  timeframe: string;
  fired_at: string;
  close: number;
  barrier: number;
  barrier_name: string;
  distance_pct: number;
  bar_label: string;
}

export async function runNow(tf: Timeframe): Promise<RunInfo> {
  const res = await fetch(`/api/scans/run?timeframe=${tf}`, { method: "POST" });
  if (!res.ok) throw new Error(await res.text());
  return res.json();
}
