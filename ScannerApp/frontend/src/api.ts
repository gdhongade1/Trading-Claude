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
  /** How wide the CPR's own period may rank among the last twenty of its kind,
   *  0 = narrowest. The width alone only says the close landed mid-range, so
   *  this is what makes a narrow CPR panel mean a tight PERIOD. 1 = no limit. */
  max_range_rank: number;
  squeeze_cpr: string;
  max_cluster_pct: number;
  swing_breakout: boolean;
  min_body_frac: number;
  /** "" | "triggered" | "armed" — which end of the LL CRC sequence. */
  llcrc: string;
  /** How far the reclaim close must clear the lower-low candle's high, in
   *  percent of that level. "Closed through the high" is otherwise satisfied by
   *  a single tick — 0.067% on a real row that was reported as a bug. */
  min_breach_pct: number;
  /** Whether the lower-low candle must have traded above its own open. A
   *  gapped-down session often opens at its high, so the level being reclaimed
   *  is where the gap started rather than a price anyone defended. */
  require_ll_upper_wick: boolean;
  /** Sessions the breakout may be old. Negative means the panel is not dated
   *  at all and lists a standing state — a coil, or a setup that dates its own
   *  break. 0 means the crossing must have begun in the session scanned. */
  fresh_sessions: number;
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
  /** Which universe the rows were filtered to. Null on the forex board, whose
   *  universe is its own and to which the Nifty tiers do not apply. */
  universe: string | null;
  /** The filter buttons to offer, in order. Empty on the forex board. */
  universes: string[];
  /** How many names the selected universe holds, so a short list reads as
   *  "few of these 50 qualified" rather than as "the scan found nothing". */
  universe_size: number;
  /** How many names the scan actually covered — the union of `universes`. */
  scanned_universe: number;
  /** Rows no filter can show, said out loud rather than silently dropped. */
  universe_notes: string[];
  scanners: ScannerPanel[];
}

/** One candle, as `/api/chart` sends it. `t` is epoch SECONDS, which is what
 *  lightweight-charts wants for a UTCTimestamp. */
export interface Candle {
  t: number; o: number; h: number; l: number; c: number; v: number;
}

export interface CprPoint { tc: number; bc: number; pivot: number }

export interface ChartData {
  symbol: string;
  timeframe: Timeframe;
  /** The bar interval behind the board name — "60m" for hourly. */
  interval: string;
  bars: Candle[];
  /** period -> one value per bar, `null` where the symbol is too young for
   *  that average. Carried through rather than dropped: every scanner treats
   *  a missing average as a refusal, and the line should begin late rather
   *  than start at a number nobody computed. */
  smas: Record<string, (number | null)[]>;
  /** interval -> the CPR in force at each bar, `null` before one exists. */
  cprs: Record<string, (CprPoint | null)[]>;
  /** Said out loud when there is nothing to draw, because an empty chart and
   *  a symbol the provider never returned look identical. */
  note: string;
}

export interface TerminalInfo {
  enabled: boolean;
  url: string;
  name: string;
  /** The query parameter that carries the ticker — "symbol" for
   *  tradingcharts. Empty for a terminal that keeps its instrument in app
   *  state instead; the button then copies the symbol rather than
   *  deep-linking. Set in backend config, never here. */
  symbol_param: string;
  /** The query parameter that carries the timeframe, and the map from OUR
   *  board ids to that terminal's codes. A board with no entry deep-links
   *  the symbol alone and lands on the terminal's default timeframe. */
  interval_param: string;
  intervals: Record<string, string>;
}

async function get<T>(path: string): Promise<T> {
  const res = await fetch(path);
  if (!res.ok) {
    const detail = await res.text().catch(() => "");
    throw new Error(`${res.status} ${res.statusText}${detail ? `: ${detail}` : ""}`);
  }
  return res.json() as Promise<T>;
}

export const fetchBoard = (tf: Timeframe, universe?: string) =>
  get<Board>(`/api/scans/latest?timeframe=${tf}` +
             (universe ? `&universe=${encodeURIComponent(universe)}` : ""));

export const fetchUniverses = () =>
  get<{ universes: string[]; default: string; scanned: number }>(
    "/api/universes");

export const fetchHealth = () => get<Record<string, unknown>>("/api/health");

export const fetchChart = (symbol: string, tf: Timeframe, bars = 300) =>
  get<ChartData>(`/api/chart?symbol=${encodeURIComponent(symbol)}` +
                 `&timeframe=${tf}&bars=${bars}`);

export const fetchTerminal = () => get<TerminalInfo>("/api/terminal");

export async function runNow(tf: Timeframe): Promise<RunInfo> {
  const res = await fetch(`/api/scans/run?timeframe=${tf}`, { method: "POST" });
  if (!res.ok) throw new Error(await res.text());
  return res.json();
}
