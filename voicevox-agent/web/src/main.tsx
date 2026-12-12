import React, { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { api } from "./api/client";
import { TOPICS, topicById, type Topic } from "./topics";
import { Devices } from "./devices";
import { PresenceHistory } from "./history";
import { speakerIdFromSelection } from "./speaker";
import "./styles.css";
type Speaker = { name: string; style_id: number; style_name: string };

function Announce() {
  // 固定URLのクエリで初期値を指定できる: /?prompt=...&speaker_id=3&topic=news (speaker_id 未指定ならランダム)
  const q = new URLSearchParams(location.search);
  const initialTopic = topicById(q.get("topic"));
  const [prompt, setPrompt] = useState(q.get("prompt") ?? initialTopic?.prompt ?? "");
  const [speakerId, setSpeakerId] = useState(q.get("speaker_id") ?? "");  // "" = ランダム
  const [selectedTopic, setSelectedTopic] = useState<string | null>(initialTopic?.id ?? null);
  const [useSearch, setUseSearch] = useState(true); // 検索グラウンディングは既定ON (話題によらない)
  const [speakers, setSpeakers] = useState<Speaker[]>([]);
  const [status, setStatus] = useState(""); const [text, setText] = useState(""); const [busy, setBusy] = useState(false);
  useEffect(() => { api.GET("/api/v1/speakers").then(({ data, error }) => {
    if (error || !data) { setStatus("キャラクター一覧を取得できませんでした。APIサーバーとVOICEVOX Engineの起動を確認してください。"); return; }
    setSpeakers(data as Speaker[]); }); }, []);

  function selectTopic(t: Topic) {
    setSelectedTopic(t.id);
    setPrompt(t.prompt);       // 選択したらプロンプトに反映 (このあと自由に編集できる)
  }
  function editPrompt(value: string) {
    setPrompt(value);
    // テンプレートから編集したら、話題の選択状態は外す (内容と選択がずれるため)
    if (selectedTopic && value !== topicById(selectedTopic)?.prompt) setSelectedTopic(null);
  }

  async function submit() {
    // 作成は 202 で即座に受理され、以後はリソースの状態をポーリングして進捗を表示する
    const labels: Record<string, string> = { pending: "キュー待ちです", generating: "文章を生成しています", synthesizing: "音声を合成しています", playing: "再生しています", cleaning: "後片付けをしています" };
    setBusy(true); setText(""); setStatus("受け付けています…");
    const { data, error } = await api.POST("/api/v1/announcements", { body: { prompt, speaker_id: speakerIdFromSelection(speakerId), speed_scale: 1.0, use_search: useSearch } });
    if (error || !data) { setBusy(false); setStatus("エラーが発生しました。APIサーバーのログを確認してください。"); return; }
    const id = data.id;
    for (let poll = 0; poll < 600; poll++) {   // 最大約10分で打ち切る (ワーカー停止時に回り続けないため)
      await new Promise(r => setTimeout(r, 1000));
      const { data: a, error: e2 } = await api.GET("/api/v1/announcements/{announcement_id}", { params: { path: { announcement_id: id } } });
      if (e2 || !a) { setBusy(false); setStatus("状態を取得できませんでした。APIサーバーの起動を確認してください。"); return; }
      if (a.state === "completed") { setBusy(false); setText(a.generated_text ?? ""); setStatus("再生が完了しました。音声ファイルは削除済みです。"); return; }
      if (a.state === "failed" || a.state === "rejected") { setBusy(false); setStatus(`エラーが発生しました（${a.error?.detail ?? "詳細不明"}）。`); return; }
      setStatus(`${labels[a.state] ?? a.state}…`);
    }
    setBusy(false); setStatus("処理が完了しませんでした。GET /health でキューの状態を確認してください。");
  }
  const statusClass = busy ? "status busy" : status.includes("エラー") ? "status error" : status ? "status done" : "status";
  return (<>
    <section className="card">
      <div className="field"><span>話題を選ぶ</span>
        <div className="chips">
          {TOPICS.map(t => (
            <button key={t.id} className={selectedTopic === t.id ? "chip active" : "chip"} onClick={() => selectTopic(t)}>
              {t.label}
            </button>))}
        </div>
      </div>
      <label className="field"><span>プロンプト</span>
        <textarea className="textarea" value={prompt} onChange={e => editPrompt(e.target.value)} rows={6}
          placeholder="例: 朝の挨拶を元気よく30秒くらいで" /></label>
      <label className="field"><span>キャラクター</span>
        <select className="select" value={speakerId} onChange={e => setSpeakerId(e.target.value)}>
          <option value="">ランダム</option>
          {speakers.map(s => <option key={s.style_id} value={s.style_id}>{s.name}（{s.style_name}）</option>)}
        </select></label>
      <label className="check-row">
        <input type="checkbox" checked={useSearch} onChange={e => setUseSearch(e.target.checked)} />
        最新情報を検索してから生成する（ニュース・天気など）
      </label>
      <button className="btn btn-primary" disabled={busy || !prompt} onClick={submit}>{busy ? "処理中…" : "生成して読み上げる"}</button>
      {status && <p className={statusClass}><span className="dot" />{status}</p>}
      {text && <blockquote className="generated">{text}</blockquote>}
    </section>
  </>);
}

function App() {
  const [view, setView] = useState<"announce" | "devices" | "history">("announce");
  const tab = (v: "announce" | "devices" | "history", label: string) => (
    <button className={view === v ? "active" : ""} onClick={() => setView(v)}>{label}</button>);
  return (<div>
    <header className="app-header">
      <div className="brand">
        <span className="logo" aria-hidden="true"><i /><i /><i /><i /></span>
        <h1>VOICEVOX Agent</h1>
      </div>
      <p className="tagline">おうちの音声エージェント — 読み上げ・お知らせ・見守り</p>
    </header>
    <nav className="tabs">{tab("announce", "読み上げ")}{tab("devices", "端末登録")}{tab("history", "入退室履歴")}</nav>
    <main className="container">
      {view === "announce" ? <Announce /> : view === "devices" ? <Devices /> : <PresenceHistory />}
    </main>
    <footer className="app-footer">VOICEVOX Agent · 家庭内LAN専用です。インターネットへ直接公開しないでください。</footer>
  </div>);
}
createRoot(document.getElementById("root")!).render(<React.StrictMode><App /></React.StrictMode>);
