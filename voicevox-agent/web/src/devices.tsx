import { useEffect, useState } from "react";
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

type Device = { id: number; mac: string; name: string; present: boolean | null; left_at: string | null; last_seen: string | null };

export function Devices() {
  const [devices, setDevices] = useState<Device[]>([]);
  const [mac, setMac] = useState(""); const [name, setName] = useState("");
  const [macError, setMacError] = useState<string | null>(null);
  const [nameError, setNameError] = useState<string | null>(null);
  const [message, setMessage] = useState("");
  const [editingId, setEditingId] = useState<number | null>(null);
  const [editName, setEditName] = useState("");
  const [editError, setEditError] = useState<string | null>(null);

  async function load() {
    const { data, error } = await api.GET("/api/v1/devices");
    if (error || !data) { setMessage("デバイス一覧を取得できませんでした。APIサーバーの起動を確認してください。"); return; }
    setDevices(data as Device[]);
  }
  useEffect(() => { load(); }, []);

  async function register() {
    const me = validateMac(mac); const ne = validateName(name);
    setMacError(me); setNameError(ne);
    if (me || ne) return;
    const { error } = await api.POST("/api/v1/devices", { body: { mac: normalizeMac(mac), name: name.trim() } });
    if (error) { setMessage("登録できませんでした（同じMACアドレスが既に登録されている可能性があります）。"); return; }
    setMac(""); setName(""); setMessage("登録しました。ネットワーク接続の監視対象になります。");
    load();
  }
  function startEdit(d: Device) {
    setEditingId(d.id); setEditName(d.name); setEditError(null);
  }
  async function saveEdit(d: Device) {
    const ne = validateName(editName); setEditError(ne);
    if (ne) return;
    const { error } = await api.PUT("/api/v1/devices/{device_id}", { params: { path: { device_id: d.id } }, body: { name: editName.trim() } });
    if (error) { setMessage("氏名を変更できませんでした。APIサーバーの起動を確認してください。"); return; }
    setEditingId(null); setMessage("氏名を変更しました。");
    load();
  }
  async function remove(d: Device) {
    if (!window.confirm(`${d.name}（${d.mac}）を削除しますか？\n削除すると監視対象から外れ、在席状態も消去されます。`)) return;
    const { error } = await api.DELETE("/api/v1/devices/{device_id}", { params: { path: { device_id: d.id } } });
    if (error) { setMessage("削除できませんでした。APIサーバーの起動を確認してください。"); return; }
    setMessage(`${d.name} を削除しました。`);
    load();
  }
  const fmt = (iso: string | null) => iso ? new Date(iso).toLocaleString("ja-JP") : "";
  const messageIsError = message.includes("できませんでした");
  return (<>
    <section className="card">
      <h2>端末登録（入退室管理）</h2>
      <p className="lead">登録した端末が自宅ネットワークに接続しているかを監視し、入室・退出時に音声でアナウンスします（話者は毎回ランダムです）。MACアドレスは、端末が自宅Wi-Fiで使うアドレスを登録してください。</p>
      <label className="field"><span>MACアドレス</span>
        <input className="input" value={mac} onChange={e => { setMac(e.target.value); if (macError) setMacError(validateMac(e.target.value)); }}
          placeholder="AA:BB:CC:DD:EE:FF" /></label>
      {macError && <p className="field-error">{macError}</p>}
      <label className="field"><span>氏名</span>
        <input className="input" value={name} onChange={e => { setName(e.target.value); if (nameError) setNameError(validateName(e.target.value)); }}
          placeholder="例: Nojima" /></label>
      {nameError && <p className="field-error">{nameError}</p>}
      <button className="btn btn-primary" onClick={register}>登録する</button>
      {message && <p className={messageIsError ? "notice error" : "notice"}>{message}</p>}
    </section>
    <section className="card">
      <div className="section-head" style={{ marginTop: 0 }}>
        <h3>登録済み端末</h3>
        <button className="btn btn-sm" onClick={load}>状態を更新</button>
      </div>
      {devices.length === 0 && <p className="empty">まだ登録がありません。</p>}
      <ul className="rows">
        {devices.map(d => (<li key={d.id} className="row-card">
          {editingId === d.id ? (<>
            <label className="field"><span>氏名</span>
              <input className="input" value={editName} onChange={e => { setEditName(e.target.value); if (editError) setEditError(validateName(e.target.value)); }} /></label>
            {editError && <p className="field-error">{editError}</p>}
            <div className="row-meta">（{d.mac}）</div>
          </>) : (<>
            <div className="row-head"><strong>{d.name}</strong><span className="mac">（{d.mac}）</span></div>
          </>)}
          <div className="row-meta">
            {d.present === null
              ? <span className="presence"><span className="dot" />未確認</span>
              : d.present
                ? <span className="presence in"><span className="dot" />在室中</span>
                : <span className="presence out"><span className="dot" />外出中（退出: {fmt(d.left_at)}）</span>}
          </div>
          {editingId === d.id ? (<div className="row-actions">
            <button className="btn btn-sm" onClick={() => saveEdit(d)}>保存</button>
            <button className="btn btn-sm" onClick={() => setEditingId(null)}>キャンセル</button>
          </div>) : (<div className="row-actions">
            <button className="btn btn-sm" onClick={() => startEdit(d)}>氏名を変更</button>
            <button className="btn btn-sm btn-danger" onClick={() => remove(d)}>削除</button>
          </div>)}
        </li>))}
      </ul>
    </section>
  </>);
}
