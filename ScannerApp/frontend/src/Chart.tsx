/**
 * One symbol's candles with the levels the scanner actually read.
 *
 * ### This is not a second opinion
 *
 * Every number drawn here comes from `/api/chart`, which computes it with the
 * same functions the board does — `levels.rolling_sma` and
 * `levels.level_series`. A chart that drew its own slightly-different CPR
 * would not be a rendering bug; it would explain a row with a picture of
 * something that never happened. `test_chart.py` asserts the agreement bar
 * for bar, and that test is the reason this component may be trusted.
 *
 * ### One CPR per board, chosen by the board and not by the scanner
 *
 * Hourly draws the weekly CPR; daily and weekly both draw the monthly. That
 * is the next period up from the bars you are looking at, and it is fixed per
 * board so the same band is in the same place on every chart of that board.
 *
 * This replaced an earlier rule — "draw exactly the CPRs that scanner tested"
 * — and the trade it makes is worth stating, because it cuts both ways:
 *
 *  - A chart can now show a band its scanner never tested. A Dow or
 *    swing-break panel tests no CPR at all and still gets the board's band,
 *    as a frame of reference rather than as a reason.
 *  - A chart can now hide a band its scanner DID test. The hourly full-stack
 *    scanner judges the daily, weekly and monthly CPR; only the weekly is
 *    drawn. When the binding level was one of the hidden ones the barrier
 *    line still carries it, labelled — e.g. a dashed line reading "daily TC"
 *    with no daily band around it. The number is there; the band is not.
 *
 * Three bands at nine lines was the reason: on an hourly chart the daily band
 * steps every session and sits on top of the candles, which is accurate and
 * unreadable at the same time.
 *
 * ### Colour
 *
 * **The hues here were specified, not chosen** — green / red / black for the
 * 20 / 50 / 200 SMA, yellow for the weekly CPR and purple for the monthly.
 * What was computed, with the `dataviz` validator against this chart's
 * `#ffffff` surface, is the exact step of each one, and the two slots nobody
 * named:
 *
 *  - **The daily CPR is blue `#1f6fd0`** — the only CPR timeframe left
 *    unspecified, and the remaining hue that clears all five others.
 *  - **The candles are lightened** to `#5cb98a` / `#ea8b93`. They have to be:
 *    SMA20 is green and SMA50 is red, so saturated candles would be the same
 *    two hues as two of the lines. At these steps every line↔candle pair is
 *    ≥ 21 ΔE in normal vision, which is what makes a line readable where it
 *    crosses a body.
 *  - **Two checks still FAIL, both knowingly.** Candle up↔down is ΔE 3.1
 *    under deuteranopia, and SMA20↔SMA50 is 5.8 — that is red-vs-green, which
 *    is the request. Both carry a secondary encoding instead: up candles are
 *    hollow, and the SMAs are ordered by line width (20 thin → 200 thick) as
 *    well as named in the legend and on the price axis.
 *  - **Black fails the chroma floor by construction.** It is achromatic, so
 *    the check does not apply to it; on white it is the most separable ink
 *    available and it was asked for.
 *
 * Within one CPR, colour carries the timeframe, so **dash carries the edge**:
 * TC and BC solid, the pivot dashed between them.
 */

import { useEffect, useRef, useState } from "react";
import {
  CandlestickSeries,
  CrosshairMode,
  LineSeries,
  LineStyle,
  createChart,
  type IChartApi,
  type ISeriesApi,
  type UTCTimestamp,
} from "lightweight-charts";
import type { ChartData, ScannerPanel, Row } from "./api";
import { fetchChart } from "./api";

// Asked for: 20 green, 50 red, 200 black. Width is the second encoding, and
// it is ordinal like the periods are — a thicker line is a slower average.
const SMA_COLOUR: Record<number, string> = {
  20: "#0e7a38",
  50: "#c81e2b",
  200: "#111111",
};
const SMA_WIDTH: Record<number, 1 | 2 | 3> = { 20: 1, 50: 2, 200: 3 };

// Asked for: weekly yellow, monthly purple. Daily is the one left open, and
// blue is the hue that clears the other five.
const CPR_COLOUR: Record<string, string> = {
  "1d": "#1f6fd0",
  "1wk": "#bd8a00",
  "1mo": "#9426ab",
};
const CPR_NAME: Record<string, string> = {
  "1d": "daily", "1wk": "weekly", "1mo": "monthly",
};
// Colour already says which timeframe, so dash is free to say which edge.
// The pivot sits between TC and BC, so dashing it keeps the band's two
// tested edges reading as a pair.
const EDGES = [
  { key: "tc", style: LineStyle.Solid, label: "TC" },
  { key: "pivot", style: LineStyle.Dashed, label: "P" },
  { key: "bc", style: LineStyle.Solid, label: "BC" },
] as const;

// Lightened for the white surface AND to stay clear of the green/red SMAs —
// see the note above. Up candles stay hollow.
const UP = "#5cb98a";
const DOWN = "#ea8b93";
const SURFACE = "#ffffff";
const GRID = "#e8ebf0";
const TEXT = "#4a5160";

/**
 * The one CPR each board draws — the next period up from its bars.
 *
 * Forex follows the hourly rule because its bars ARE hourly: the board's
 * interval comes from `forex.every_minutes` in settings and defaults to 60.
 * If that is ever set to something daily, change this with it.
 */
const BOARD_CPR: Record<string, string> = {
  hourly: "1wk",
  daily: "1mo",
  weekly: "1mo",
  forex: "1wk",
};

/** Always exactly one, or none if a board is added without an entry. */
function cprsNamed(panel: ScannerPanel): string[] {
  const one = BOARD_CPR[panel.timeframe];
  return one ? [one] : [];
}

export default function Chart(
  { panel, row, onClose }:
  { panel: ScannerPanel; row: Row; onClose: () => void },
) {
  const box = useRef<HTMLDivElement>(null);
  const [data, setData] = useState<ChartData | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    let live = true;
    setData(null);
    setError("");
    fetchChart(row.symbol, panel.timeframe)
      .then((d) => live && setData(d))
      .catch((e) => live && setError(String(e)));
    return () => { live = false; };
  }, [row.symbol, panel.timeframe]);

  useEffect(() => {
    if (!box.current || !data || data.bars.length === 0) return;

    const chart: IChartApi = createChart(box.current, {
      height: 340,
      layout: { background: { color: SURFACE }, textColor: TEXT,
                fontSize: 11 },
      grid: { vertLines: { color: GRID }, horzLines: { color: GRID } },
      // Auto — the price scale refits to whatever is in view, matching the
      // terminal's "Auto (fits data to screen)". It is lightweight-charts'
      // default; set explicitly so it cannot regress unnoticed, since the
      // chart is rebuilt on every open and a fixed scale would silently
      // clip a band that sits outside the candles' own range.
      rightPriceScale: { borderColor: GRID, autoScale: true },
      timeScale: { borderColor: GRID, timeVisible: panel.timeframe === "hourly" },
      crosshair: { mode: CrosshairMode.Normal },
      localization: { priceFormatter: (p: number) => p.toFixed(2) },
    });

    // Hollow up-candles: direction stays readable without relying on the
    // red/green pair, which is the one thing the palette validator fails.
    const candles: ISeriesApi<"Candlestick"> = chart.addSeries(
      CandlestickSeries, {
        // Transparent, not white: a line crossing an up-body stays visible
        // through it, which on a 12-series chart matters more than the body.
        upColor: "rgba(0,0,0,0)", downColor: DOWN,
        borderUpColor: UP, borderDownColor: DOWN,
        wickUpColor: UP, wickDownColor: DOWN,
      });
    candles.setData(data.bars.map((b) => ({
      time: b.t as UTCTimestamp, open: b.o, high: b.h, low: b.l, close: b.c,
    })));

    // A `null` average means the symbol is too young for it. Dropping the
    // point rather than plotting a zero is the same refusal the scanners
    // make, carried through to the picture.
    for (const [period, values] of Object.entries(data.smas)) {
      const line = chart.addSeries(LineSeries, {
        color: SMA_COLOUR[Number(period)] ?? SMA_COLOUR[20],
        lineWidth: SMA_WIDTH[Number(period)] ?? 2,
        title: `SMA${period}`,
        priceLineVisible: false, lastValueVisible: true,
      });
      line.setData(data.bars.flatMap((b, i) =>
        values[i] == null ? [] : [{ time: b.t as UTCTimestamp, value: values[i]! }]));
    }

    // Only the CPRs this scanner tested. Three lines per band — TC, pivot,
    // BC; v5 has no band series — and the CPR only moves at period
    // boundaries, so a plain line already renders as the staircase it is.
    //
    // Only TC takes a price-axis label, and `title` is cleared on the other
    // two rather than just `lastValueVisible` — a titled series labels the
    // axis either way. Measured: with all nine titled, the axis showed nine
    // CPR tags and pushed the three SMAs and the barrier into a pile. The
    // other edges are identified by position (TC on top, BC below, pivot
    // dashed between) and by the crosshair.
    for (const interval of cprsNamed(panel)) {
      const values = data.cprs[interval];
      if (!values) continue;
      const colour = CPR_COLOUR[interval] ?? CPR_COLOUR["1d"];
      for (const edge of EDGES) {
        const line = chart.addSeries(LineSeries, {
          color: colour, lineWidth: 1, lineStyle: edge.style,
          title: edge.key === "tc"
            ? `${CPR_NAME[interval] ?? interval} CPR` : "",
          priceLineVisible: false, lastValueVisible: edge.key === "tc",
        });
        line.setData(data.bars.flatMap((b, i) => {
          const c = values[i];
          return c == null
            ? [] : [{ time: b.t as UTCTimestamp, value: c[edge.key] }];
        }));
      }
    }

    // The number the row already shows, now located on the chart.
    candles.createPriceLine({
      price: row.barrier, color: TEXT, lineWidth: 1,
      lineStyle: LineStyle.LargeDashed, axisLabelVisible: true,
      title: row.barrier_name,
    });

    chart.timeScale().fitContent();
    const resize = () =>
      box.current && chart.applyOptions({ width: box.current.clientWidth });
    resize();
    window.addEventListener("resize", resize);
    return () => { window.removeEventListener("resize", resize); chart.remove(); };
  }, [data, panel, row]);

  return (
    <div className="chart">
      <div className="chart-head">
        <strong>{row.symbol}</strong>
        <span className="dim">{data?.interval ?? panel.timeframe}</span>
        {data?.note && <span className="warn">{data.note}</span>}
        <Legend panel={panel} smas={Object.keys(data?.smas ?? {})} />
        <button className="chart-close" onClick={onClose} aria-label="Close chart">
          ✕
        </button>
      </div>
      {error && <div className="banner error">{error}</div>}
      {!data && !error && <p className="empty">Loading…</p>}
      {data && data.bars.length === 0 && (
        <p className="empty">{data.note || "No bars cached for this symbol."}</p>
      )}
      <div ref={box} className="chart-canvas" />
    </div>
  );
}

/**
 * Always present, because with more than one series identity must not rest on
 * colour alone. The CPR entries repeat the dash so the key matches the mark.
 */
function Legend({ panel, smas }: { panel: ScannerPanel; smas: string[] }) {
  const cprs = cprsNamed(panel);
  if (smas.length + cprs.length < 2) return null;
  return (
    <span className="chart-legend">
      {smas.map((p) => (
        <span key={p} className="key">
          {/* Floored at 2px: the chart's 1px SMA20 is legible over candles,
              but a 1px swatch in 11px text is not. */}
          <i style={{ background: SMA_COLOUR[Number(p)] ?? SMA_COLOUR[20],
                      height: Math.max(2, SMA_WIDTH[Number(p)] ?? 2) }} />
          SMA{p}
        </span>
      ))}
      {cprs.map((i) => (
        <span key={i} className="key">
          <i style={{ background: CPR_COLOUR[i] ?? CPR_COLOUR["1d"] }} />
          {CPR_NAME[i] ?? i} CPR
        </span>
      ))}
      {cprs.length > 0 && (
        // Says the dash code once rather than three times. Without it the
        // dashed line in the middle of a band has no name.
        <span className="key note">TC · BC solid, pivot dashed</span>
      )}
    </span>
  );
}
