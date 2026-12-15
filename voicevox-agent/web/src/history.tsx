import { useEffect, useRef, useState } from "react";
import { useMachine } from "@xstate/react";
import { createLoadMachine, isLoading, loadData, type LoadEvent } from "./loadMachine";
import { sendChecked } from "./stateMachine";
import { api } from "./api/client";

export type PresenceEvent = {
  id: number; device_id: number | null; mac: string; name: string;
  kind: string; at: string; absence_sec: number | null; absence_text: string | null;
};
type Device = { id: number; name: string };

export function eventKindLabel(kind: string): string {
  return kind === "returned" ? "入室" : kind === "left" ? "退出" : kind;
}

export function formatEventTime(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const p = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}/${p(d.getMonth() + 1)}/${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}

export function describeEvent(e: PresenceEvent): string {
  if (e.kind === "returned") {
    return e.absence_text ? `外出時間は ${e.absence_text}` : "外出時間は不明";
  }
  return "";
}

export type PeriodQuery = { since?: string; until?: string };

/**
 * 開始日・終了日 (yyyy-mm-dd) を API の since/until (ISO 8601) に変換する。
 * 期間は開始日の0時以上・終了日の翌日0時未満とし、終了日当日を丸ごと含める (日本時間)。
 */
export function periodQuery(startDate: string, endDate: string): { query: PeriodQuery; error: string | null } {
  if (startDate && endDate && startDate > endDate) {
    return { query: {}, error: "開始日は終了日以前の日付を指定してください。" };
  }
  const query: PeriodQuery = {};
  if (startDate) query.since = `${startDate}T00:00:00+09:00`;
  if (endDate) {
    const [y, m, d] = endDate.split("-").map(Number);
    const next = new Date(Date.UTC(y, m - 1, d + 1));
    const pad = (n: number) => String(n).padStart(2, "0");
    query.until = `${next.getUTCFullYear()}-${pad(next.getUTCMonth() + 1)}-${pad(next.getUTCDate())}T00:00:00+09:00`;
  }
  return { query, error: null };
}

export const PAGE_SIZE = 50;

/** 総件数から総ページ数を求める (0件でも1ページとして扱う)。 */
export function totalPages(total: number, perPage: number = PAGE_SIZE): number {
  return Math.max(1, Math.ceil(total / perPage));
}


export type DailyAbsence = { date: string; absence_sec: number; count: number };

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
    series.push(byDate.get(d) ?? { date: d, absence_sec: 0, count: 0 });
  }
  return series;
}

/** 外出時間の秒数をグラフ用の短い表記にする。 */
export function formatAbsenceHours(sec: number): string {
  if (sec <= 0) return "0";
  if (sec < 3600) return `${Math.round(sec / 60)}分`;
  return `${(sec / 3600).toFixed(1)}時間`;
}

function AbsenceChart({ series }: { series: DailyAbsence[] }) {
  const [hover, setHover] = useState<number | null>(null);
  const hitRefs = useRef<(SVGRectElement | null)[]>([]);
  // フィルタ変更で系列が変わったら、古い位置のツールチップを残さない
  useEffect(() => { setHover(null); }, [series]);
  const focusIndex = hover ?? series.length - 1;
  const W = 720, H = 260, padL = 52, padR = 12, padT = 26, padB = 32;
  const plotW = W - padL - padR, plotH = H - padT - padB;
  const maxSec = Math.max(0, ...series.map(d => d.absence_sec));
  const maxHours = Math.max(1, Math.ceil(maxSec / 3600));
  const slot = plotW / Math.max(1, series.length);
  const barW = Math.max(2, slot * 0.7);
  const labelStep = Math.ceil(series.length / 10);
  const y = (sec: number) => padT + plotH - (sec / (maxHours * 3600)) * plotH;
  return (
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
                  aria-label={`${Number(d.date.slice(5, 7))}月${Number(d.date.slice(8, 10))}日 外出${formatAbsenceHours(d.absence_sec)}（${d.count}回）`}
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
            <rect x={x} y={y(d.absence_sec)} width={barW} pointerEvents="none"
                  height={Math.max(0, padT + plotH - y(d.absence_sec))} rx={2}
                  className={hover === i ? "chart-bar chart-bar-hover" : "chart-bar"} />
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
        const label = `${m}/${day} ${formatAbsenceHours(d.absence_sec)}（${d.count}回）`;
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
  );
}

// 一覧・ページ番号・総件数は一体で保持し、ページャーの表示が
// 表示中の一覧と常に一致するようにする (取得中は前回の結果を表示し続ける)
type HistoryPage = { events: PresenceEvent[]; page: number; total: number };
const historyMachine = createLoadMachine<HistoryPage>("presenceHistory");

export function PresenceHistory() {
  // 取得状態 (取得中 / 取得済み / エラー) はステートマシンで管理する。
  // 取得中・エラー時も前回の一覧は表示し続ける (previous に保持)
  const [eventsState, , eventsActor] = useMachine(historyMachine);
  const eventsValue = eventsState.value;
  const loaded = loadData(eventsValue, eventsState.context);
  const events = loaded?.events ?? [];
  const page = loaded?.page ?? 0;
  const total = loaded?.total ?? 0;
  const dispatchEvents = (event: LoadEvent<HistoryPage>) => sendChecked(eventsActor, event);
  const [devices, setDevices] = useState<Device[]>([]);
  const [daily, setDaily] = useState<DailyAbsence[] | null>(null);
  const [dailyError, setDailyError] = useState(false);
  const [deviceId, setDeviceId] = useState<string>("");
  const [startDate, setStartDate] = useState("");
  const [endDate, setEndDate] = useState("");
  const { error: periodError } = periodQuery(startDate, endDate);
  const filtered = Boolean(deviceId || startDate || endDate);

  const loadSeqRef = useRef(0);
  async function load(id: string, start: string, end: string, pageIndex: number, fetchChart = true) {
    // フィルタやページを素早く切り替えたとき、古いリクエストの応答が
    // 新しい結果を上書きしないよう、最新の取得だけを反映する
    const { query: period, error } = periodQuery(start, end);
    if (error) return;
    const seq = ++loadSeqRef.current;
    dispatchEvents({ type: "LOAD" });
    const query = { limit: PAGE_SIZE, offset: pageIndex * PAGE_SIZE,
                    ...(id ? { device_id: Number(id) } : {}), ...period };
    const range = chartRange(start, end, new Date());
    const chartQuery = { ...(id ? { device_id: Number(id) } : {}),
                         ...periodQuery(range.start, range.end).query };
    const [eventsRes, dailyRes] = await Promise.all([
      api.GET("/api/v1/presence/events", { params: { query } }),
      // ページ移動だけのときはグラフを再取得しない (フィルタは変わらないため)
      fetchChart
        ? api.GET("/api/v1/presence/absence/daily", { params: { query: chartQuery } })
        : Promise.resolve(null),
    ]);
    if (seq !== loadSeqRef.current) return;
    if (dailyRes) {
      if (dailyRes.data) {
        setDaily(fillDailySeries(dailyRes.data as DailyAbsence[], range.start, range.end));
        setDailyError(false);
      } else {
        setDailyError(true);   // 前回のグラフは表示し続ける
      }
    }
    const { data, error: err, response } = eventsRes;
    if (err || !data) { dispatchEvents({ type: "LOAD_FAILED", message: "履歴の取得に失敗しました" }); return; }
    const totalCount = Number(response.headers.get("X-Total-Count") ?? NaN);
    const totalResolved = Number.isNaN(totalCount) ? pageIndex * PAGE_SIZE + data.length : totalCount;
    // 件数が減って現在のページが範囲外になったら、最終ページへ移動する。
    // 総件数と実データがずれて最終ページでも空の場合は、無限に再取得しないようそのまま表示する
    if (data.length === 0 && pageIndex > 0 && totalResolved > 0) {
      const lastPage = totalPages(totalResolved) - 1;
      if (lastPage < pageIndex) { load(id, start, end, lastPage); return; }
    }
    dispatchEvents({ type: "LOADED",
                     data: { events: data as PresenceEvent[], page: pageIndex, total: totalResolved } });
  }

  // フィルタ変更時は先頭ページに戻る
  function reloadFirstPage(id: string, start: string, end: string) {
    load(id, start, end, 0);
  }
  function movePage(next: number) {
    load(deviceId, startDate, endDate, next, false);
  }

  useEffect(() => {
    (async () => {
      const { data } = await api.GET("/api/v1/devices");
      if (data) setDevices((data as Device[]).map(d => ({ id: d.id, name: d.name })));
    })();
    load("", "", "", 0);
  }, []);

  const pages = totalPages(total);
  const rangeStart = total === 0 ? 0 : page * PAGE_SIZE + 1;
  const rangeEnd = Math.min(page * PAGE_SIZE + events.length, total);
  const pager = (
    <div className="pager">
      <button className="btn btn-sm" onClick={() => movePage(page - 1)}
              disabled={page <= 0 || isLoading(eventsValue)}>前へ</button>
      <span className="pager-info">{total}件中 {rangeStart}–{rangeEnd}件（{page + 1} / {pages}ページ）</span>
      <button className="btn btn-sm" onClick={() => movePage(page + 1)}
              disabled={page >= pages - 1 || isLoading(eventsValue)}>次へ</button>
    </div>
  );

  return (
    <section className="card">
      <h2>入退室履歴</h2>
      <div className="toolbar">
        <label>端末
          <select className="select" value={deviceId} onChange={e => { setDeviceId(e.target.value); reloadFirstPage(e.target.value, startDate, endDate); }}>
            <option value="">すべて</option>
            {devices.map(d => <option key={d.id} value={d.id}>{d.name}</option>)}
          </select>
        </label>
        <label>開始日
          <input type="date" className="input" value={startDate}
                 onChange={e => { setStartDate(e.target.value); reloadFirstPage(deviceId, e.target.value, endDate); }} />
        </label>
        <label>終了日
          <input type="date" className="input" value={endDate}
                 onChange={e => { setEndDate(e.target.value); reloadFirstPage(deviceId, startDate, e.target.value); }} />
        </label>
        {(startDate || endDate) && (
          <button className="btn btn-sm" onClick={() => { setStartDate(""); setEndDate(""); reloadFirstPage(deviceId, "", ""); }}>期間をクリア</button>
        )}
        <button className="btn btn-sm" onClick={() => load(deviceId, startDate, endDate, page)} disabled={isLoading(eventsValue)}>{isLoading(eventsValue) ? "取得中…" : "更新"}</button>
      </div>
      {periodError && <p className="notice error">{periodError}</p>}
      {eventsState.matches("error") && <p className="notice error">{eventsState.context.message}</p>}
      {eventsState.matches("ready") && events.length === 0 && (
        <p className="empty">{filtered ? "条件に一致する履歴はありません。" : "履歴はまだありません。"}</p>
      )}
      <div className="chart-box">
        <div className="chart-head">
          <strong>日別外出時間</strong>
          <span className="chart-caption">
            日付を跨ぐ外出は日ごとに分割して計上{startDate || endDate ? "" : `（直近${CHART_DAYS}日）`}
          </span>
        </div>
        {dailyError && <p className="notice error">グラフの取得に失敗しました{daily ? "（前回の表示を続けています）" : ""}</p>}
        {daily === null
          ? <p className="empty">読み込み中…</p>
          : daily.some(d => d.absence_sec > 0)
            ? <AbsenceChart series={daily} />
            : <p className="empty">この期間の外出記録はありません。</p>}
      </div>
      {total > 0 && pager}
      <ul className="rows">
        {events.map(e => {
          const desc = describeEvent(e);
          return (
          <li key={e.id} className="row-card">
            <div className="row-head">
              <span className={e.kind === "returned" ? "badge badge-in" : "badge badge-out"}>{eventKindLabel(e.kind)}</span>
              <strong>{e.name}</strong>
              <span className="mac">{formatEventTime(e.at)}</span>
            </div>
            {desc && <div className="row-meta">{desc}</div>}
            {e.device_id === null && <div className="row-meta">（削除済みの端末）</div>}
          </li>
          );
        })}
      </ul>
      {total > 0 && pager}
    </section>
  );
}
