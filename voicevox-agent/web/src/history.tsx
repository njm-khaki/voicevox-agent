import { useEffect, useState } from "react";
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

export function PresenceHistory() {
  const [events, setEvents] = useState<PresenceEvent[]>([]);
  const [devices, setDevices] = useState<Device[]>([]);
  const [deviceId, setDeviceId] = useState<string>("");
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  async function load(id: string) {
    setLoading(true); setError(null);
    const query = id ? { limit: 100, device_id: Number(id) } : { limit: 100 };
    const { data, error: err } = await api.GET("/api/v1/presence/events", { params: { query } });
    setLoading(false);
    if (err || !data) { setError("履歴の取得に失敗しました"); return; }
    setEvents(data as PresenceEvent[]);
  }

  useEffect(() => {
    (async () => {
      const { data } = await api.GET("/api/v1/devices");
      if (data) setDevices((data as Device[]).map(d => ({ id: d.id, name: d.name })));
    })();
    load("");
  }, []);

  return (
    <section className="card">
      <h2>入退室履歴</h2>
      <div className="toolbar">
        <label>端末
          <select className="select" value={deviceId} onChange={e => { setDeviceId(e.target.value); load(e.target.value); }}>
            <option value="">すべて</option>
            {devices.map(d => <option key={d.id} value={d.id}>{d.name}</option>)}
          </select>
        </label>
        <button className="btn btn-sm" onClick={() => load(deviceId)} disabled={loading}>{loading ? "取得中…" : "更新"}</button>
      </div>
      {error && <p className="notice error">{error}</p>}
      {!error && events.length === 0 && !loading && <p className="empty">履歴はまだありません。</p>}
      <ul className="rows">
        {events.map(e => (
          <li key={e.id} className="row-card">
            <div className="row-head">
              <span className={e.kind === "returned" ? "badge badge-in" : "badge badge-out"}>{eventKindLabel(e.kind)}</span>
              <strong>{e.name}</strong>
              <span className="mac">{formatEventTime(e.at)}</span>
            </div>
            {describeEvent(e) && <div className="row-meta">{describeEvent(e)}</div>}
            {e.device_id === null && <div className="row-meta">（削除済みの端末）</div>}
          </li>
        ))}
      </ul>
    </section>
  );
}
