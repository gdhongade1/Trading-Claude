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
 * ### Why only some CPRs are drawn
 *
 * The panel exists to answer "why is this name here". So the chart draws the
 * CPRs *that scanner* names and no others: a band nobody tested is a band
 * that invites a wrong conclusion. A full-stack scanner names three, the new
 * band rungs name one, and a Dow or swing-break panel names none.
 *
 * ### Colour
 *
 * Picked with the `dataviz` skill's validator rather than by eye, against this
 * app's `#0f1115` surface and its existing candle green/red:
 *
 *  - **SMAs are a single blue ramp, not three hues.** 20 / 50 / 200 is an
 *    ORDERED family, so it takes a sequential encoding. `#3d7fd9 → #6fa6f0 →
 *    #a8cdf8` passes monotone-lightness, step-gap, single-hue and
 *    light-end-contrast (4.71:1).
 *  - **CPR bands are one amber**, separated from each other by dash rather
 *    than hue, and directly labelled. Three more hues could not be found that
 *    clear both candle colours: aqua collides with the candle green (ΔE 5.8,
 *    normal vision) and orange with the candle red (ΔE 8.4).
 *  - **Up candles are hollow.** Red/green alone is ΔE 3.7 under deuteranopia —
 *    the one pair the validator still fails, and it is the app's pre-existing
 *    token pair. Fill is the secondary encoding that makes direction readable
 *    without colour.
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

// Validated: ordinal ramp, monotone lightness, 4.71:1 at the dark end.
const SMA_RAMP: Record<number, string> = {
  200: "#3d7fd9",
  50: "#6fa6f0",
  20: "#a8cdf8",
};
const CPR_HUE = "#d28e05";
// Dash carries the timeframe, since one hue carries "this is a CPR".
const CPR_DASH: Record<string, LineStyle> = {
  "1d": LineStyle.Dotted,
  "1wk": LineStyle.Dashed,
  "1mo": LineStyle.Solid,
};
const CPR_NAME: Record<string, string> = {
  "1d": "daily", "1wk": "weekly", "1mo": "monthly",
};

const UP = "#38b26b";
const DOWN = "#e05260";
const GRID = "#262b36";
const TEXT = "#8b93a5";

/** Which CPRs this scanner actually tested — see the note above. */
function cprsNamed(panel: ScannerPanel): string[] {
  const named = [
    ...panel.above_cprs, ...panel.below_cprs, ...panel.short_of_cprs,
  ];
  if (panel.narrow_cpr) named.push(panel.narrow_cpr);
  if (panel.squeeze_cpr) named.push(panel.squeeze_cpr);
  return [...new Set(named)];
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
      layout: { background: { color: "transparent" }, textColor: TEXT,
                fontSize: 11 },
      grid: { vertLines: { color: GRID }, horzLines: { color: GRID } },
      rightPriceScale: { borderColor: GRID },
      timeScale: { borderColor: GRID, timeVisible: panel.timeframe === "hourly" },
      crosshair: { mode: CrosshairMode.Normal },
      localization: { priceFormatter: (p: number) => p.toFixed(2) },
    });

    // Hollow up-candles: direction stays readable without relying on the
    // red/green pair, which is the one thing the palette validator fails.
    const candles: ISeriesApi<"Candlestick"> = chart.addSeries(
      CandlestickSeries, {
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
      const colour = SMA_RAMP[Number(period)] ?? SMA_RAMP[20];
      const line = chart.addSeries(LineSeries, {
        color: colour, lineWidth: 2, title: `SMA${period}`,
        priceLineVisible: false, lastValueVisible: true,
      });
      line.setData(data.bars.flatMap((b, i) =>
        values[i] == null ? [] : [{ time: b.t as UTCTimestamp, value: values[i]! }]));
    }

    // Only the CPRs this scanner tested. Two lines per band — v5 has no band
    // series — and the CPR only moves at period boundaries, so a plain line
    // already renders as the staircase it is.
    for (const interval of cprsNamed(panel)) {
      const values = data.cprs[interval];
      if (!values) continue;
      for (const edge of ["tc", "bc"] as const) {
        const line = chart.addSeries(LineSeries, {
          color: CPR_HUE, lineWidth: 1,
          lineStyle: CPR_DASH[interval] ?? LineStyle.Solid,
          title: edge === "tc" ? `${CPR_NAME[interval] ?? interval} CPR` : "",
          priceLineVisible: false, lastValueVisible: edge === "tc",
        });
        line.setData(data.bars.flatMap((b, i) => {
          const c = values[i];
          return c == null ? [] : [{ time: b.t as UTCTimestamp, value: c[edge] }];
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
          <i style={{ background: SMA_RAMP[Number(p)] ?? SMA_RAMP[20] }} />
          SMA{p}
        </span>
      ))}
      {cprs.map((i) => (
        <span key={i} className="key">
          <i className={`dash dash-${i}`} style={{ background: CPR_HUE }} />
          {CPR_NAME[i] ?? i} CPR
        </span>
      ))}
    </span>
  );
}
