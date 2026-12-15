import React, { useEffect, useRef, useState } from "react";
import { useMachine } from "@xstate/react";
import { createRoot } from "react-dom/client";
import { api } from "./api/client";
import { TOPICS, topicById, type Topic } from "./topics";
import { Devices } from "./devices";
import { PresenceHistory } from "./history";
import { buildAnnounceBody, type AnnounceMode } from "./announceRequest";
import { announceMachine, announceStatusView, isAnnounceBusy, type AnnounceEvent } from "./announceMachine";
import { createLoadMachine, loadData, type LoadEvent } from "./loadMachine";
import { sendChecked } from "./stateMachine";
import "./styles.css";
type Speaker = { name: string; style_id: number; style_name: string };
const speakersMachine = createLoadMachine<Speaker[]>("speakers");

function Announce() {
  // 固定URLのクエリで初期値を指定できる: /?prompt=...&speaker_id=3&topic=news (speaker_id 未指定ならランダム)
  // 直接読み上げは /?text=... (text 指定時は直接読み上げモードで開く)
  const q = new URLSearchParams(location.search);
  const initialTopic = topicById(q.get("topic"));
  const [mode, setMode] = useState<AnnounceMode>(q.get("text") !== null ? "direct" : "generate");
  const [submittedMode, setSubmittedMode] = useState<AnnounceMode>("generate");  // 実行中ジョブの表示用 (途中で切替えても表示がぶれない)
  const [prompt, setPrompt] = useState(q.get("prompt") ?? initialTopic?.prompt ?? "");
  const [text, setText] = useState(q.get("text") ?? "");
  const [speakerId, setSpeakerId] = useState(q.get("speaker_id") ?? "");  // "" = ランダム
  const [selectedTopic, setSelectedTopic] = useState<string | null>(initialTopic?.id ?? null);
  const [useSearch, setUseSearch] = useState(true); // 検索グラウンディングは既定ON (話題によらない)
  // キャラクター一覧の取得状態と、読み上げジョブの状態は別々のステートマシンで管理する
  // (従来は取得失敗もジョブ進捗と同じ status 文字列に書いており、関心が混ざっていた)
  const [speakersState, , speakersActor] = useMachine(speakersMachine);
  const speakers = loadData(speakersState.value, speakersState.context) ?? [];
  const [job, , jobActor] = useMachine(announceMachine);
  const jobValue = job.value;
  const busy = isAnnounceBusy(jobValue);
  const statusView = announceStatusView(jobValue, job.context, submittedMode);
  const dispatchSpeakers = (event: LoadEvent<Speaker[]>) => sendChecked(speakersActor, event);
  const dispatchJob = (event: AnnounceEvent) => sendChecked(jobActor, event);
  // タブ切替で画面が破棄されたらポーリングを止める (サーバー側の再生は継続する)
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => { mountedRef.current = false; };
  }, []);
  useEffect(() => { api.GET("/api/v1/speakers").then(({ data, error }) => {
    if (error || !data) { dispatchSpeakers({ type: "LOAD_FAILED", message: "キャラクター一覧を取得できませんでした。APIサーバーとVOICEVOX Engineの起動を確認してください。" }); return; }
    dispatchSpeakers({ type: "LOADED", data: data as Speaker[] }); }); }, []);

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
    // 作成は 202 で即座に受理され、以後はリソースの状態をポーリングして進捗を表示する。
    // 進捗は announceMachine のイベントとして dispatch し、表示は状態から導出する
    if (busy) return;   // 二重送信は状態マシンでも禁止されるが、通常操作ではここで止める
    setSubmittedMode(mode);
    dispatchJob({ type: "SUBMIT" });
    const { data, error } = await api.POST("/api/v1/announcements",
      { body: buildAnnounceBody(mode, prompt, text, speakerId, useSearch) });
    if (error || !data) { dispatchJob({ type: "SUBMIT_FAILED", message: "エラーが発生しました。APIサーバーのログを確認してください。" }); return; }
    const id = data.id;
    dispatchJob({ type: "ACCEPTED", announcementId: id });
    for (let poll = 0; poll < 600; poll++) {   // 最大約10分で打ち切る (ワーカー停止時に回り続けないため)
      await new Promise(r => setTimeout(r, 1000));
      if (!mountedRef.current) return;   // 画面が破棄されていたらポーリング終了 (再生自体はサーバー側で継続)
      const { data: a, error: e2 } = await api.GET("/api/v1/announcements/{announcement_id}", { params: { path: { announcement_id: id } } });
      if (e2 || !a) { dispatchJob({ type: "POLL_FAILED", message: "状態を取得できませんでした。APIサーバーの起動を確認してください。" }); return; }
      if (a.state === "completed") { dispatchJob({ type: "POLL_COMPLETED", text: a.generated_text ?? "" }); return; }
      if (a.state === "failed" || a.state === "rejected") { dispatchJob({ type: "POLL_FAILED", message: `エラーが発生しました（${a.error?.detail ?? "詳細不明"}）。` }); return; }
      dispatchJob({ type: "POLL_UPDATE", serverState: a.state });
    }
    dispatchJob({ type: "POLL_TIMEOUT" });
  }
  return (<>
    <section className="card">
      <div className="field"><span>読み上げモード</span>
        <div className="chips">
          <button className={mode === "generate" ? "chip active" : "chip"} onClick={() => setMode("generate")}>AI生成</button>
          <button className={mode === "direct" ? "chip active" : "chip"} onClick={() => setMode("direct")}>直接読み上げ</button>
        </div>
      </div>
      {mode === "generate" && (
        <div className="field"><span>話題を選ぶ</span>
          <div className="chips">
            {TOPICS.map(t => (
              <button key={t.id} className={selectedTopic === t.id ? "chip active" : "chip"} onClick={() => selectTopic(t)}>
                {t.label}
              </button>))}
          </div>
        </div>
      )}
      {mode === "generate" ? (
        <label className="field"><span>プロンプト</span>
          <textarea className="textarea" value={prompt} onChange={e => editPrompt(e.target.value)} rows={6} maxLength={2000}
            placeholder="例: 朝の挨拶を元気よく30秒くらいで" /></label>
      ) : (
        <label className="field"><span>読み上げる文章</span>
          <textarea className="textarea" value={text} onChange={e => setText(e.target.value)} rows={6} maxLength={2000}
            placeholder="例: お風呂が沸きました。そろそろ入ってください。" /></label>
      )}
      <label className="field"><span>キャラクター</span>
        <select className="select" value={speakerId} onChange={e => setSpeakerId(e.target.value)}>
          <option value="">ランダム</option>
          {speakers.map(s => <option key={s.style_id} value={s.style_id}>{s.name}（{s.style_name}）</option>)}
        </select></label>
      {speakersState.matches("error") && <p className="field-error">{speakersState.context.message}</p>}
      {mode === "generate" && (
        <label className="check-row">
          <input type="checkbox" checked={useSearch} onChange={e => setUseSearch(e.target.checked)} />
          最新情報を検索してから生成する（ニュース・天気など）
        </label>
      )}
      <button className="btn btn-primary" disabled={busy || !(mode === "generate" ? prompt.trim() : text.trim())} onClick={submit}>
        {busy ? "処理中…" : mode === "generate" ? "生成して読み上げる" : "読み上げる"}
      </button>
      {statusView && <p className={`status ${statusView.tone}`}><span className="dot" />{statusView.message}</p>}
      {job.matches("completed") && job.context.text && <blockquote className="generated">{job.context.text}</blockquote>}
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
