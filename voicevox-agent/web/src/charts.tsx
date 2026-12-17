import { useEffect, useRef, useState } from "react";

// 日別外出時間の棒グラフと外出時間帯グラフ。どちらも端末ごとに色分け＋凡例＋
// レーン分割で表示し、数値はホバー／タップ／キーボードフォーカス時のみ出す。

export type DailyAbsenceDevice = { mac: string; name: string; intervals: [number, number][] };
export type DailyAbsence = { date: string; absence_sec: number; count: number; intervals: [number, number][]; devices?: DailyAbsenceDevice[] };

export const CHART_DAYS = 30;
export const CHART_MAX_DAYS = 92;

function toDateStr(d: Date): string {
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}
function addDays(dateStr: string, days: number): string {
  const [y, m, d] = dateStr.split("-").map(Number);
  return toDateStr(new Date(y, m - 1, d + days));
}
function diffDays(start: string, end: string): number {
  const [y1, m1, d1] = start.split("-").map(Number);
  const [y2, m2, d2] = end.split("-").map(Number);
  return Math.round((Date.UTC(y2, m2 - 1, d2) - Date.UTC(y1, m1 - 1, d1)) / 86400000);
}

/**
 * グラフ表示期間 (開始日・終了日) を決める。
 * 期間未指定は直近30日、片側だけ指定はもう片側を補い、長すぎる場合は直近92日に丸める。
 */
export function chartRange(startDate: string, endDate: string, today: Date): { start: string; end: string } {
  // 集計は日本時間の日付で行うため、「今日」も日本時間で判定する
  const todayStr = new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Tokyo" }).format(today);
  let end = endDate && endDate < todayStr ? endDate : todayStr;
  let start = startDate || addDays(end, -(CHART_DAYS - 1));
  if (diffDays(start, end) > CHART_MAX_DAYS - 1) start = addDays(end, -(CHART_MAX_DAYS - 1));
  if (start > end) start = end;
  return { start, end };
}

/** 集計結果に記録のない日を0で埋め、連続した日別系列にする。 */
export function fillDailySeries(rows: DailyAbsence[], start: string, end: string): DailyAbsence[] {
  const byDate = new Map(rows.map(r => [r.date, r]));
  const series: DailyAbsence[] = [];
  for (let d = start; d <= end; d = addDays(d, 1)) {
    series.push(byDate.get(d) ?? { date: d, absence_sec: 0, count: 0, intervals: [], devices: [] });
  }
  return series;
}

/** その日の0時からの分を "8:05" 形式にする (1440分は "24:00")。 */
export function formatClock(minutes: number): string {
  const m = Math.min(1440, Math.max(0, Math.round(minutes)));
  return `${Math.floor(m / 60)}:${String(m % 60).padStart(2, "0")}`;
}

/** 外出時間の秒数をグラフ用の短い表記にする。 */
export function formatAbsenceHours(sec: number): string {
  if (sec <= 0) return "0";
  if (sec < 3600) return `${Math.round(sec / 60)}分`;
  return `${(sec / 3600).toFixed(1)}時間`;
}

/** 端末ごとの外出時間 (秒) を時間帯から求める。 */
export function deviceDurationSec(dev: DailyAbsenceDevice): number {
  return dev.intervals.reduce((sum, [a, b]) => sum + (b - a) * 60, 0);
}

export function AbsenceChart({ series, deviceMacs = [] }: { series: DailyAbsence[]; deviceMacs?: string[] }) {
  const [hover, setHover] = useState<number | null>(null);
  const hitRefs = useRef<(SVGRectElement | null)[]>([]);
  // フィルタ変更で系列が変わったら、古い位置のツールチップを残さない
  useEffect(() => { setHover(null); }, [series]);
  const focusIndex = hover ?? series.length - 1;
  const W = 720, H = 260, padL = 52, padR = 12, padT = 26, padB = 32;
  const plotW = W - padL - padR, plotH = H - padT - padB;
  const { legend, colorOf, laneOf, lanes } = deviceLayout(series, deviceMacs);
  const maxSec = Math.max(0, ...series.flatMap(d =>
    d.devices && d.devices.length > 0 ? d.devices.map(deviceDurationSec) : [d.absence_sec]));
  const maxHours = Math.max(1, Math.ceil(maxSec / 3600));
  const slot = plotW / Math.max(1, series.length);
  const barW = Math.max(2, slot * 0.7);
  const labelStep = Math.ceil(series.length / 10);
  const y = (sec: number) => padT + plotH - (sec / (maxHours * 3600)) * plotH;
  const dayLabel = (d: DailyAbsence, maxDevices?: number) => {
    const devs = (d.devices ?? []).filter(dev => deviceDurationSec(dev) > 0);
    if (devs.length === 0) return `外出${formatAbsenceHours(d.absence_sec)}（${d.count}回）`;
    const shown = maxDevices === undefined ? devs : devs.slice(0, maxDevices);
    const text = shown.map(dev => `${dev.name} ${formatAbsenceHours(deviceDurationSec(dev))}`).join("、");
    return devs.length > shown.length ? `${text} ほか${devs.length - shown.length}端末` : text;
  };
  return (
    <>
    <ChartLegend legend={legend} />
    <svg className="chart" viewBox={`0 0 ${W} ${H}`} role="img" aria-label="日別外出時間グラフ"
         onMouseLeave={() => setHover(null)}>
      {[0, 0.5, 1].map(ratio => (
        <g key={ratio}>
          <line x1={padL} x2={W - padR} y1={y(maxHours * 3600 * ratio)} y2={y(maxHours * 3600 * ratio)}
                className="chart-grid" />
          <text x={padL - 8} y={y(maxHours * 3600 * ratio) + 4} textAnchor="end" className="chart-axis">
            {maxHours * ratio}時間
          </text>
        </g>
      ))}
      {series.map((d, i) => {
        const x = padL + i * slot + (slot - barW) / 2;
        const [, m, day] = d.date.split("-").map(Number);
        return (
          <g key={d.date}>
            {/* 数値は常時表示せず、マウスオーバー (タップ・フォーカス) した棒だけツールチップで出す。
                当たり判定は棒の有無によらず列全体にする */}
            <rect x={padL + i * slot} y={padT} width={slot} height={plotH}
                  fill="transparent" className="chart-hit"
                  ref={el => { hitRefs.current[i] = el; }}
                  tabIndex={i === focusIndex ? 0 : -1}
                  role="button"
                  aria-label={`${Number(d.date.slice(5, 7))}月${Number(d.date.slice(8, 10))}日 ${dayLabel(d)}`}
                  onMouseEnter={() => setHover(i)}
                  onClick={() => setHover(hover === i ? null : i)}
                  onFocus={() => setHover(i)} onBlur={() => setHover(null)}
                  onKeyDown={e => {
                    if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
                    e.preventDefault();
                    const next = Math.min(series.length - 1,
                      Math.max(0, i + (e.key === "ArrowRight" ? 1 : -1)));
                    hitRefs.current[next]?.focus();
                  }} />
            {(d.devices && d.devices.length > 0
              ? d.devices.map(dev => ({ sec: deviceDurationSec(dev), color: colorOf.get(dev.mac), lane: laneOf.get(dev.mac) ?? 0 }))
              : [{ sec: d.absence_sec, color: DEVICE_COLORS[0], lane: 0 }]
            ).sort((a, b) => b.sec - a.sec).map(({ sec, color, lane }, j) => (
              <rect key={j} x={padL + i * slot + (slot / lanes) * lane + (slot / lanes - barW / lanes) / 2}
                    y={y(sec)} width={Math.max(1, barW / lanes)} pointerEvents="none"
                    height={Math.max(0, padT + plotH - y(sec))} rx={2} fill={color}
                    className={hover === i ? "chart-bar chart-bar-hover" : "chart-bar"} />
            ))}
            {i % labelStep === 0 && (
              <text x={x + barW / 2} y={H - 10} textAnchor="middle" className="chart-axis">
                {m}/{day}
              </text>
            )}
          </g>
        );
      })}
      {hover !== null && series[hover] && (() => {
        const d = series[hover];
        const [, m, day] = d.date.split("-").map(Number);
        const label = truncateTooltipLabel(`${m}/${day} ${dayLabel(d, 2)}`, W - padL - padR);
        // 全角13px・半角7.5px換算でツールチップ幅を見積もる
        const boxW = [...label].reduce((w, c) => w + (c.charCodeAt(0) > 0x2000 ? 13 : 7.5), 20);
        const cx = padL + hover * slot + slot / 2;
        const boxX = Math.min(Math.max(cx - boxW / 2, padL), W - padR - boxW);
        const boxY = Math.max(2, y(d.absence_sec) - 36);
        return (
          <g pointerEvents="none">
            <rect x={boxX} y={boxY} width={boxW} height={28} rx={6} className="chart-tooltip" />
            <text x={boxX + boxW / 2} y={boxY + 19} textAnchor="middle" className="chart-tooltip-text">
              {label}
            </text>
          </g>
        );
      })()}
    </svg>
    </>
  );
}

/** 外出時間帯の一覧を "8:30–19:15、20:00–22:30" 形式にする。max 指定時は残りを「ほかN件」に丸める。 */
export function bandLabel(intervals: [number, number][] | undefined, max?: number): string {
  const list = intervals ?? [];
  if (list.length === 0) return "外出なし";
  const shown = max === undefined ? list : list.slice(0, max);
  const text = shown.map(([a, b]) => `${formatClock(a)}–${formatClock(b)}`).join("、");
  return list.length > shown.length ? `${text} ほか${list.length - shown.length}件` : text;
}

/** ツールチップのラベルを描画幅に収まるよう切り詰める (長い端末名対策)。
 *  全角13px・半角7.5px換算で幅を見積もり、超える場合は末尾を「…」にする。
 *  aria-label 側は切り詰めないため、全文はスクリーンリーダーで読める。 */
export function truncateTooltipLabel(label: string, maxWidth: number): string {
  const charW = (c: string) => (c.charCodeAt(0) > 0x2000 ? 13 : 7.5);
  if ([...label].reduce((w, c) => w + charW(c), 20) <= maxWidth) return label;
  let out = "";
  let w = 20 + 13;  // 余白 + 省略記号
  for (const c of label) {
    if (w + charW(c) > maxWidth) break;
    out += c; w += charW(c);
  }
  return out + "…";
}

/** 端末ごとの色分けパレット (明暗どちらのテーマでも判別しやすい色)。 */
export const DEVICE_COLORS = ["#2f9e6e", "#3b82c4", "#e08a2e", "#8b5cf6", "#d6567a", "#2aa5a0", "#b7791f", "#64748b"];

/** 系列に登場する端末を MAC 順に集め、色を割り当てる (凡例と着色で共通)。
 *  色は「登録済み端末全体 (deviceMacs) の MAC 順での位置」で決めるため、
 *  期間・端末フィルタで系列内の端末が減っても同じ端末の色は変わらない。
 *  登録済みに無い端末 (削除済み等) は登録済みの後ろに MAC 順で並べる。 */
export function collectDevices(series: DailyAbsence[], deviceMacs: string[] = []):
    { mac: string; name: string; color: string }[] {
  const byMac = new Map<string, string>();
  for (const d of series) for (const dev of d.devices ?? []) byMac.set(dev.mac, dev.name);
  const universe = [...new Set(deviceMacs)].sort((a, b) => a.localeCompare(b));
  const extras = [...byMac.keys()].filter(mac => !universe.includes(mac))
    .sort((a, b) => a.localeCompare(b));
  const order = [...universe, ...extras];
  return [...byMac.entries()].sort(([a], [b]) => a.localeCompare(b))
    .map(([mac, name]) => ({ mac, name, color: DEVICE_COLORS[order.indexOf(mac) % DEVICE_COLORS.length] }));
}

/** 凡例・色・レーン割り当てを両グラフで共通化する。
 *  同一時間帯の重なりで色が隠れないよう日付の列を端末ごとのレーンに分けるが、
 *  端末が多すぎるとレーンが細くなりすぎるため、5台以上は重ね描きに戻す。 */
function deviceLayout(series: DailyAbsence[], deviceMacs: string[] = []) {
  const legend = collectDevices(series, deviceMacs);
  return {
    legend,
    colorOf: new Map(legend.map(d => [d.mac, d.color])),
    laneOf: new Map(legend.map((d, i) => [d.mac, i])),
    lanes: legend.length >= 2 && legend.length <= 4 ? legend.length : 1,
  };
}

function ChartLegend({ legend }: { legend: ReturnType<typeof collectDevices> }) {
  if (legend.length === 0) return null;
  return (
    <div className="chart-legend">
      {legend.map(d => (
        <span key={d.mac} className="chart-legend-item">
          <span className="chart-legend-swatch" style={{ background: d.color }} />{d.name}
        </span>
      ))}
    </div>
  );
}

/** 縦軸=時刻 (0:00が原点)、横軸=日付で、外出時間帯を端末ごとに色分けして着色するグラフ。 */
export function AbsenceTimeline({ series, deviceMacs = [] }: { series: DailyAbsence[]; deviceMacs?: string[] }) {
  const [hover, setHover] = useState<number | null>(null);
  const hitRefs = useRef<(SVGRectElement | null)[]>([]);
  useEffect(() => { setHover(null); }, [series]);
  const focusIndex = hover ?? series.length - 1;
  const W = 720, H = 420, padL = 52, padR = 12, padT = 16, padB = 32;
  const plotW = W - padL - padR, plotH = H - padT - padB;
  const slot = plotW / Math.max(1, series.length);
  const labelStep = Math.ceil(series.length / 10);
  // 0:00を原点 (左下) とし、時刻は上方向に増える
  const y = (min: number) => padT + plotH - (min / 1440) * plotH;
  const { legend, colorOf, laneOf, lanes } = deviceLayout(series, deviceMacs);
  const dayLabel = (d: DailyAbsence, maxDevices?: number) => {
    const devs = d.devices ?? [];
    if (devs.length === 0) return bandLabel(d.intervals, 3);
    const shown = maxDevices === undefined ? devs : devs.slice(0, maxDevices);
    const text = shown.map(dev => `${dev.name} ${bandLabel(dev.intervals, 2)}`).join("、");
    return devs.length > shown.length ? `${text} ほか${devs.length - shown.length}端末` : text;
  };
  return (
    <>
    <ChartLegend legend={legend} />
    <svg className="chart" viewBox={`0 0 ${W} ${H}`} role="img" aria-label="日付ごとの外出時間帯グラフ"
         onMouseLeave={() => setHover(null)}>
      {[0, 360, 720, 1080, 1440].map(min => (
        <g key={min}>
          <line x1={padL} x2={W - padR} y1={y(min)} y2={y(min)} className="chart-grid" />
          <text x={padL - 8} y={y(min) + 4} textAnchor="end" className="chart-axis">
            {formatClock(min)}
          </text>
        </g>
      ))}
      {series.map((d, i) => {
        const [, m, day] = d.date.split("-").map(Number);
        return (
          <g key={d.date}>
            <rect x={padL + i * slot} y={padT} width={slot} height={plotH}
                  fill="transparent" className="chart-hit"
                  ref={el => { hitRefs.current[i] = el; }}
                  tabIndex={i === focusIndex ? 0 : -1}
                  role="button"
                  aria-label={`${m}月${day}日 ${dayLabel(d)}`}
                  onMouseEnter={() => setHover(i)}
                  onClick={() => setHover(hover === i ? null : i)}
                  onFocus={() => setHover(i)} onBlur={() => setHover(null)}
                  onKeyDown={e => {
                    if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
                    e.preventDefault();
                    const next = Math.min(series.length - 1,
                      Math.max(0, i + (e.key === "ArrowRight" ? 1 : -1)));
                    hitRefs.current[next]?.focus();
                  }} />
            {(d.devices && d.devices.length > 0
              ? d.devices.flatMap(dev => dev.intervals.map(([a, b]) =>
                  ({ a, b, color: colorOf.get(dev.mac), lane: laneOf.get(dev.mac) ?? 0 })))
              : (d.intervals ?? []).map(([a, b]) => ({ a, b, color: DEVICE_COLORS[0], lane: 0 }))
            ).sort((x, y) => (y.b - y.a) - (x.b - x.a))  // 大きい帯から描き、小さい帯を上に重ねる
             .map(({ a, b, color, lane }, j) => (
              <rect key={j} x={padL + i * slot + (slot / lanes) * lane + 0.5} y={y(b)}
                    width={Math.max(1, slot / lanes - 1)}
                    height={Math.max(1, y(a) - y(b))} pointerEvents="none"
                    fill={color}
                    className={hover === i ? "chart-band chart-bar-hover" : "chart-band"} />
            ))}
            {i % labelStep === 0 && (
              <text x={padL + i * slot + slot / 2} y={H - 10} textAnchor="middle" className="chart-axis">
                {m}/{day}
              </text>
            )}
          </g>
        );
      })}
      {hover !== null && series[hover] && (() => {
        const d = series[hover];
        const [, m, day] = d.date.split("-").map(Number);
        const label = truncateTooltipLabel(`${m}/${day} ${dayLabel(d, 2)}`, W - padL - padR);
        const boxW = [...label].reduce((w, c) => w + (c.charCodeAt(0) > 0x2000 ? 13 : 7.5), 20);
        const cx = padL + hover * slot + slot / 2;
        const boxX = Math.min(Math.max(cx - boxW / 2, padL), W - padR - boxW);
        return (
          <g pointerEvents="none">
            <rect x={boxX} y={2} width={boxW} height={28} rx={6} className="chart-tooltip" />
            <text x={boxX + boxW / 2} y={21} textAnchor="middle" className="chart-tooltip-text">
              {label}
            </text>
          </g>
        );
      })()}
    </svg>
    </>
  );
}

// 一覧・ページ番号・総件数は一体で保持し、ページャーの表示が
// 表示中の一覧と常に一致するようにする (取得中は前回の結果を表示し続ける)
