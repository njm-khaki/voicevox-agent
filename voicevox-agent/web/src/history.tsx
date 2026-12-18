import { useEffect, useRef, useState } from "react";
import { useMachine } from "@xstate/react";
import { createLoadMachine, isLoading, loadData, type LoadEvent } from "./loadMachine";
import { sendChecked } from "./stateMachine";
import { api } from "./api/client";
import { AbsenceChart, AbsenceTimeline, chartRange, fillDailySeries, CHART_DAYS, type DailyAbsence } from "./charts";

export type PresenceEvent = {
  id: number; device_id: number | null; mac: string; name: string;
  kind: string; at: string; absence_sec: number | null; absence_text: string | null;
};
type Device = { id: number; mac: string; name: string };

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



type HistoryPage = { events: PresenceEvent[]; page: number; total: number };
const historyMachine = createLoadMachine<HistoryPage>("presenceHistory");
const dailyMachine = createLoadMachine<DailyAbsence[]>("dailyAbsence");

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
  // グラフ系列も取得状態マシンで管理する。「データなし + エラー + 読み込み中」の
  // あり得ない組み合わせをフラグで表さず、状態そのものが世界を表す
  const [dailyState, , dailyActor] = useMachine(dailyMachine);
  const daily = loadData(dailyState.value, dailyState.context);
  const dailyError = dailyState.matches("error");
  const dispatchDaily = (event: LoadEvent<DailyAbsence[]>) => sendChecked(dailyActor, event);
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
    if (fetchChart) dispatchDaily({ type: "LOAD" });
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
        dispatchDaily({ type: "LOADED",
                        data: fillDailySeries(dailyRes.data as DailyAbsence[], range.start, range.end) });
      } else {
        dispatchDaily({ type: "LOAD_FAILED", message: "グラフの取得に失敗しました" });  // 前回のグラフは previous で表示し続ける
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
      if (data) setDevices((data as Device[]).map(d => ({ id: d.id, mac: d.mac, name: d.name })));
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
          ? <p className="empty">{dailyError ? "グラフを表示できません。" : "読み込み中…"}</p>
          : daily.some(d => d.absence_sec > 0)
            ? <AbsenceChart series={daily} deviceMacs={devices.map(d => d.mac)} />
            : <p className="empty">この期間の外出記録はありません。</p>}
      </div>
      {daily !== null && daily.some(d => d.absence_sec > 0) && (
        <div className="chart-box">
          <div className="chart-head">
            <strong>外出時間帯</strong>
            <span className="chart-caption">縦軸は時刻、着色部分が外出していた時間帯です</span>
          </div>
          <AbsenceTimeline series={daily} deviceMacs={devices.map(d => d.mac)} />
        </div>
      )}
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
