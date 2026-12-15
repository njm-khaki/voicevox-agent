import { useEffect, useState } from "react";
import { useMachine } from "@xstate/react";
import { createLoadMachine, loadData, type LoadEvent } from "./loadMachine";
import { sendChecked } from "./stateMachine";
import { api } from "./api/client";

// ---- バリデーション (Webアプリ側で実施する) ----
const MAC_PATTERNS = [
  /^[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}$/,
  /^[0-9A-Fa-f]{2}(-[0-9A-Fa-f]{2}){5}$/,
  /^[0-9A-Fa-f]{12}$/,
];
export function validateMac(value: string): string | null {
  const v = value.trim();
  if (!v) return "MACアドレスを入力してください";
  if (!MAC_PATTERNS.some(p => p.test(v))) return "形式が正しくありません（例: AA:BB:CC:DD:EE:FF）";
  return null;
}
export function validateName(value: string): string | null {
  const v = value.trim();
  if (!v) return "氏名を入力してください";
  if (v.length > 50) return "氏名は50文字以内で入力してください";
  return null;
}
export function normalizeMac(value: string): string {
  const d = value.replace(/[^0-9A-Fa-f]/g, "").toLowerCase();
  return [0,2,4,6,8,10].map(i => d.slice(i, i+2)).join(":");
}

type Device = { id: number; mac: string; name: string; is_owner: boolean; present: boolean | null; left_at: string | null; last_seen: string | null };

const devicesMachine = createLoadMachine<Device[]>("devices");

export function Devices() {
  // 一覧の取得状態はステートマシンで管理する。通知は種別 (info / error) を持たせ、
  // エラー表示の判定をメッセージ文字列の部分一致に頼らない
  const [devicesState, , devicesActor] = useMachine(devicesMachine);
  const devices = loadData(devicesState.value, devicesState.context) ?? [];
  const dispatchDevices = (event: LoadEvent<Device[]>) => sendChecked(devicesActor, event);
  const [mac, setMac] = useState(""); const [name, setName] = useState("");
  const [isOwner, setIsOwner] = useState(false);
  const [macError, setMacError] = useState<string | null>(null);
  const [nameError, setNameError] = useState<string | null>(null);
  const [notice, setNotice] = useState<{ kind: "info" | "error"; text: string } | null>(null);
  const [editing, setEditing] = useState<{ id: number; name: string; error: string | null } | null>(null);
  const [operating, setOperating] = useState(false);   // 登録・保存・削除の二重実行防止

  async function load() {
    dispatchDevices({ type: "LOAD" });
    const { data, error } = await api.GET("/api/v1/devices");
    if (error || !data) { dispatchDevices({ type: "LOAD_FAILED", message: "デバイス一覧を取得できませんでした。APIサーバーの起動を確認してください。" }); return; }
    dispatchDevices({ type: "LOADED", data: data as Device[] });
  }
  useEffect(() => { load(); }, []);

  async function register() {
    if (operating) return;
    const me = validateMac(mac); const ne = validateName(name);
    setMacError(me); setNameError(ne);
    if (me || ne) return;
    setOperating(true);
    try {
    const { error } = await api.POST("/api/v1/devices", { body: { mac: normalizeMac(mac), name: name.trim(), is_owner: isOwner } });
    if (error) { setNotice({ kind: "error", text: "登録できませんでした（同じMACアドレスが既に登録されている可能性があります）。" }); return; }
    setMac(""); setName(""); setIsOwner(false); setNotice({ kind: "info", text: "登録しました。ネットワーク接続の監視対象になります。" });
    await load();
    } finally { setOperating(false); }
  }
  function startEdit(d: Device) {
    setEditing({ id: d.id, name: d.name, error: null });
  }
  async function saveEdit(d: Device) {
    if (!editing || operating) return;
    const ne = validateName(editing.name);
    if (ne) { setEditing({ ...editing, error: ne }); return; }
    setOperating(true);
    try {
      const { error } = await api.PUT("/api/v1/devices/{device_id}", { params: { path: { device_id: d.id } }, body: { name: editing.name.trim(), is_owner: d.is_owner } });
      if (error) { setNotice({ kind: "error", text: "氏名を変更できませんでした。APIサーバーの起動を確認してください。" }); return; }
      setEditing(null); setNotice({ kind: "info", text: "氏名を変更しました。" });
      await load();
    } finally { setOperating(false); }
  }
  async function toggleOwner(d: Device) {
    if (operating) return;
    setOperating(true);
    try {
      const { error } = await api.PUT("/api/v1/devices/{device_id}",
        { params: { path: { device_id: d.id } }, body: { name: d.name, is_owner: !d.is_owner } });
      if (error) { setNotice({ kind: "error", text: "オーナー区分を変更できませんでした。APIサーバーの起動を確認してください。" }); return; }
      setNotice({ kind: "info", text: d.is_owner ? `${d.name} のオーナー登録を外しました。` : `${d.name} をオーナー端末にしました。` });
      await load();
    } finally { setOperating(false); }
  }
  async function remove(d: Device) {
    if (operating) return;
    if (!window.confirm(`${d.name}（${d.mac}）を削除しますか？\n削除すると監視対象から外れ、在席状態も消去されます。`)) return;
    setOperating(true);
    try {
      const { error } = await api.DELETE("/api/v1/devices/{device_id}", { params: { path: { device_id: d.id } } });
      if (error) { setNotice({ kind: "error", text: "削除できませんでした。APIサーバーの起動を確認してください。" }); return; }
      if (editing?.id === d.id) setEditing(null);
      setNotice({ kind: "info", text: `${d.name} を削除しました。` });
      await load();
    } finally { setOperating(false); }
  }
  const fmt = (iso: string | null) => iso ? new Date(iso).toLocaleString("ja-JP") : "";
  return (<>
    <section className="card">
      <h2>端末登録（入退室管理）</h2>
      <p className="lead">登録した端末が自宅ネットワークに接続しているかを監視し、入室・退出時に音声でアナウンスします（話者は毎回ランダムです）。MACアドレスは、端末が自宅Wi-Fiで使うアドレスを登録してください。オーナー端末として登録した端末が全て外出中の場合、朝の目覚ましは実行されません（オーナー端末は複数登録できます）。</p>
      <label className="field"><span>MACアドレス</span>
        <input className="input" value={mac} onChange={e => { setMac(e.target.value); if (macError) setMacError(validateMac(e.target.value)); }}
          placeholder="AA:BB:CC:DD:EE:FF" /></label>
      {macError && <p className="field-error">{macError}</p>}
      <label className="field"><span>氏名</span>
        <input className="input" value={name} onChange={e => { setName(e.target.value); if (nameError) setNameError(validateName(e.target.value)); }}
          placeholder="例: Nojima" /></label>
      {nameError && <p className="field-error">{nameError}</p>}
      <label className="check-row">
        <input type="checkbox" checked={isOwner} onChange={e => setIsOwner(e.target.checked)} />
        オーナー端末として登録する（全オーナー端末が外出中だと目覚ましを実行しません）
      </label>
      <button className="btn btn-primary" onClick={register} disabled={operating}>登録する</button>
      {notice && <p className={notice.kind === "error" ? "notice error" : "notice"}>{notice.text}</p>}
    </section>
    <section className="card">
      <div className="section-head" style={{ marginTop: 0 }}>
        <h3>登録済み端末</h3>
        <button className="btn btn-sm" onClick={load}>状態を更新</button>
      </div>
      {devicesState.matches("error") && <p className="notice error">{devicesState.context.message}</p>}
      {devicesState.matches("ready") && devices.length === 0 && <p className="empty">まだ登録がありません。</p>}
      <ul className="rows">
        {devices.map(d => (<li key={d.id} className="row-card">
          {editing?.id === d.id ? (<>
            <label className="field"><span>氏名</span>
              <input className="input" value={editing.name} onChange={e => setEditing({ ...editing, name: e.target.value, error: editing.error ? validateName(e.target.value) : null })} /></label>
            {editing.error && <p className="field-error">{editing.error}</p>}
            <div className="row-meta">（{d.mac}）</div>
          </>) : (<>
            <div className="row-head"><strong>{d.name}</strong>
              {d.is_owner && <span className="badge badge-owner">オーナー</span>}
              <span className="mac">（{d.mac}）</span></div>
          </>)}
          <div className="row-meta">
            {d.present === null
              ? <span className="presence"><span className="dot" />未確認</span>
              : d.present
                ? <span className="presence in"><span className="dot" />在室中</span>
                : <span className="presence out"><span className="dot" />外出中（退出: {fmt(d.left_at)}）</span>}
          </div>
          {editing?.id === d.id ? (<div className="row-actions">
            <button className="btn btn-sm" onClick={() => saveEdit(d)} disabled={operating}>保存</button>
            <button className="btn btn-sm" onClick={() => setEditing(null)}>キャンセル</button>
          </div>) : (<div className="row-actions">
            <button className="btn btn-sm" onClick={() => startEdit(d)}>氏名を変更</button>
            <button className="btn btn-sm" onClick={() => toggleOwner(d)} disabled={operating}>
              {d.is_owner ? "オーナーを外す" : "オーナーにする"}</button>
            <button className="btn btn-sm btn-danger" onClick={() => remove(d)} disabled={operating}>削除</button>
          </div>)}
        </li>))}
      </ul>
    </section>
  </>);
}
