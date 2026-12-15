"""VOICEVOX Agent API: プロンプト -> Gemini API で文章生成 -> VOICEVOX で音声合成
-> サーバー接続スピーカーで再生 -> 再生完了後に音声ファイルを削除する。

Swagger UI : /docs   OpenAPI JSON: /openapi.json
再生はサーバー側で行う (ブラウザ再生ではタブを閉じた時点で完了/削除を保証できないため)。
削除は try/finally で保証し、再生失敗時もファイルは残さない。
"""
import asyncio, logging, os, random, re, time, uuid, wave
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
import httpx
from fastapi import FastAPI, HTTPException, Query, Response
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, model_validator
from app.presence import (PresenceStore, PresenceTracker, format_absence,
                          normalize_mac, scan_present_macs)
from app.scheduler import compute_next_fire, owner_gate_allows, parse_hhmm
from app.state_machine import AnnounceJob, AnnounceQueue, InvalidTransitionError, JobEvent, JobState

log = logging.getLogger("voicevox_agent")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

VOICEVOX_URL = os.getenv("VOICEVOX_URL", "http://voicevox:50021")
# Gemini API (APIキーは .env の GEMINI_API_KEY で指定する)
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.8-flash")
GEMINI_BASE_URL = os.getenv("GEMINI_BASE_URL", "https://generativelanguage.googleapis.com")
GEMINI_MAX_OUTPUT_TOKENS = int(os.getenv("GEMINI_MAX_OUTPUT_TOKENS", "16384"))
GEMINI_THINKING_LEVEL = os.getenv("GEMINI_THINKING_LEVEL", "")  # 例: MEDIUM (Hydrogen では思考が出力予算を消費するため、原稿生成では MEDIUM 推奨)
MAX_TEXT_CHARS = int(os.getenv("MAX_TEXT_CHARS", "1000"))
SYNTHESIS_CHUNK_CHARS = int(os.getenv("SYNTHESIS_CHUNK_CHARS", "100"))  # 合成1回あたりの上限文字数 (長文合成の失敗回避)
def _parse_speaker_id(raw: str | None) -> int | None:
    """環境変数の話者IDを解釈する。空欄・不正値は None (= ランダム) とみなす。"""
    try:
        return int(raw) if raw is not None else None
    except ValueError:
        return None

DEFAULT_SPEAKER_ID: int | None = _parse_speaker_id(os.getenv("DEFAULT_SPEAKER_ID", ""))
AUDIO_TMP_DIR = Path(os.getenv("AUDIO_TMP_DIR", "/tmp/audio"))
PLAYBACK_COMMAND = os.getenv("PLAYBACK_COMMAND", "paplay")
# リクエストは無制限の実行キューに積み、ワーカーが1件ずつ順に処理する (件数制限なし)。
# 状態管理は app/state_machine.py のステートマシン + AnnounceQueue (登録簿) で行う
# JOB_TIMEOUT_SEC は「処理時間」のみの期限であり、キュー待ち時間は含めない
JOB_TIMEOUT_SEC = int(os.getenv("JOB_TIMEOUT_SEC", "600"))
# 定期タスク: 毎朝の目覚まし + 今日のニュース (話者は既定でランダム)
SCHEDULE_ENABLED = os.getenv("SCHEDULE_ENABLED", "true").lower() in ("1", "true", "yes")
SCHEDULE_HOUR, SCHEDULE_MINUTE = parse_hhmm(os.getenv("SCHEDULE_TIME", "07:00"))
SCHEDULE_TIMEZONE = os.getenv("SCHEDULE_TIMEZONE", "Asia/Tokyo")
SCHEDULE_SPEAKER_NAME = os.getenv("SCHEDULE_SPEAKER_NAME", "")  # 空 = 毎回ランダム
SCHEDULE_SPEAKER_STYLE = os.getenv("SCHEDULE_SPEAKER_STYLE", "ノーマル")
SCHEDULE_GRACE_MINUTES = int(os.getenv("SCHEDULE_GRACE_MINUTES", "10"))
# 入退室管理 (デバイスのネットワーク接続監視)
PRESENCE_ENABLED = os.getenv("PRESENCE_ENABLED", "true").lower() in ("1", "true", "yes")
PRESENCE_SCAN_INTERVAL_SEC = int(os.getenv("PRESENCE_SCAN_INTERVAL_SEC", "20"))
PRESENCE_LEAVE_AGING_SEC = float(os.getenv("PRESENCE_LEAVE_AGING_SEC", "180"))
PRESENCE_RETURN_CONFIRM_SCANS = int(os.getenv("PRESENCE_RETURN_CONFIRM_SCANS", "2"))
PRESENCE_SUBNET = os.getenv("PRESENCE_SUBNET", "")  # 空 = 自動検出 (/24)
PRESENCE_DB_PATH = Path(os.getenv("PRESENCE_DB_PATH", "/data/presence.db"))
PRESENCE_SPEAKER_NAME = os.getenv("PRESENCE_SPEAKER_NAME", "")  # 空 = 毎回ランダム
PRESENCE_SPEAKER_STYLE = os.getenv("PRESENCE_SPEAKER_STYLE", "ノーマル")
presence_store: PresenceStore  # lifespan で初期化する (型注釈のみ宣言)
presence_tracker = PresenceTracker(PRESENCE_LEAVE_AGING_SEC, PRESENCE_RETURN_CONFIRM_SCANS)
SCHEDULE_PROMPT = os.getenv("SCHEDULE_PROMPT",
    "目覚ましの挨拶をしてください。元気よく「おはよう」と呼びかけ、今日の主要なニュースを調べて3つほど簡潔に伝え、最後に今日一日への応援の言葉を添えてください")
# キューはイベントループに紐づく asyncio.Queue を内包するため、import 時ではなく
# lifespan (アプリのイベントループ上) で生成する。モジュール変数は「現在のインスタンス」
# への参照として保持する (テストや複数ループ環境でも壊れないようにするため)。
queue: AnnounceQueue  # lifespan で初期化する (型注釈のみ宣言)

# キャラクター別の話し方プロファイル (キー: VOICEVOXの話者名)。
# 音声の声色は Engine 側の style が決めるが、語尾・一人称・口調は「文章」を作る生成AI側で
# 指定しないと反映されないため、ここで文章生成用に定義する。
# 未登録キャラは話者名から汎用プロファイルで代替する (プロファイル参照)。
CHARACTER_PROFILES: dict[str, str] = {
    "ずんだもん": "一人称は「ボク」。語尾は「〜なのだ」「〜のだ」を基本とする元気で素直な口調。東北のずんだ餅の妖精として明るく話す。",
    "四国めたん": "一人称は「あたし」。語尾は「〜わ」「〜のよ」「〜だわ」を基本とする、少し背伸びしたお姉さん風の口調。",
    "春日部つむぎ": "一人称は「あたし」。語尾は「〜じゃん」「〜だし」「〜よね」を基本とする、今どきのギャル風でテンションの高い口調。",
    "雨晴はう": "一人称は「わたし」。語尾は「〜です」「〜ます」「〜だよ」を基本とする、明るく元気で丁寧な口調。",
    "波音リツ": "一人称は「ボク」。語尾は「〜だぜ」「〜だな」を基本とする、少年っぽく快活な口調。",
    "冥鳴ひまり": "一人称は「わたし」。語尾は「〜です」「〜だよ」を基本とする、落ち着いた穏やかな口調。",
    "もち子さん": "一人称は「わたし」。語尾は「〜です」「〜ます」を基本とする、丁寧で穏やかな大人の女性の口調。",
    "玄野武宏": "一人称は「私」。語尾は「〜です」「〜ます」を基本とする、落ち着いた丁寧な男性の口調。",
    "青山龍星": "一人称は「俺」。語尾は「〜だ」「〜だな」を基本とする、低く落ち着いた男性の口調。",
    "剣崎雌雄": "一人称は「私」。語尾は「〜です」「〜ます」を基本とする、知的で穏やかな男性の口調。",
}
def character_profile(name: str) -> str:
    if name in CHARACTER_PROFILES:
        return CHARACTER_PROFILES[name]
    return (f"キャラクター「{name}」として話す。そのキャラクターの一般的な一人称・語尾・口調に合わせること。"
            "判断に迷う場合は、親しみやすい自然な口調にする。")

# 読み上げ専用ルール: AIの回答が「そのまま音声合成に投げて話せる」形になるよう制約する
SPEAKABLE_RULES = """【読み上げ原稿のルール】(出力は音声合成エンジンにそのまま渡される)
- 口語体で書くこと。書き言葉・論文調・箇条書きの文体にしない
- 出力は読み上げる本文のみ。前置き・挨拶代わりの説明・まとめ・後書きは付けない
- 見出し、箇条書き、番号リスト、マークダウン記法は使わない
- 絵文字、顔文字、記号 (※ # * / 〜 の装飾的使用など) は使わない。括弧書きやト書き (例: (笑)) も使わない
- 英字の略語やURLは使わない。必要な場合はカタカナの読みに置き換える
- 数字や日付は、読み上げて自然な表記にする (例: 2026年12月8日、3つ、午前9時)
- 一文は短く (目安40字以内)、文と文の間は読点ではなく句点で区切る
- 同じ語尾を不自然に繰り返しすぎない。ただしキャラクターの特徴語尾は維持する"""
@asynccontextmanager
async def lifespan(app: FastAPI):
    AUDIO_TMP_DIR.mkdir(parents=True, exist_ok=True)
    for leftover in AUDIO_TMP_DIR.glob("*.wav"):  # 前回異常終了時の残留ファイルを掃除
        leftover.unlink(missing_ok=True)
    global queue, presence_store
    queue = AnnounceQueue()
    presence_store = PresenceStore(PRESENCE_DB_PATH)
    app.state.queue = queue
    app.state.http = httpx.AsyncClient(timeout=120, trust_env=False)
    app.state.worker = asyncio.create_task(worker_loop())  # キューを順に処理するワーカー
    app.state.scheduler = asyncio.create_task(scheduler_loop()) if SCHEDULE_ENABLED else None
    app.state.presence = asyncio.create_task(presence_monitor_loop()) if PRESENCE_ENABLED else None
    if PRESENCE_ENABLED:
        log.info("presence monitor enabled: interval=%ds leave_aging=%gs return_confirm=%d db=%s",
                 PRESENCE_SCAN_INTERVAL_SEC, PRESENCE_LEAVE_AGING_SEC,
                 PRESENCE_RETURN_CONFIRM_SCANS, PRESENCE_DB_PATH)
    if SCHEDULE_ENABLED:
        owners = presence_store.owner_status()["owners"]
        log.info("schedule enabled: daily %02d:%02d (%s) speaker=%s owner_devices=%d%s",
                 SCHEDULE_HOUR, SCHEDULE_MINUTE, SCHEDULE_TIMEZONE,
                 SCHEDULE_SPEAKER_NAME or "ランダム", owners,
                 " (全オーナー外出時は目覚ましOFF)" if owners and PRESENCE_ENABLED else "")
    yield
    app.state.worker.cancel()
    if app.state.scheduler:
        app.state.scheduler.cancel()
    if app.state.presence:
        app.state.presence.cancel()
    await app.state.http.aclose()

app = FastAPI(title="VOICEVOX Agent API", version="2.15.6", lifespan=lifespan,
              description="プロンプトから文章を生成し、VOICEVOXで合成してサーバーのスピーカーで再生するAPI")
# CORSは同一オリジン配信 (nginx中継) では不要。Vite開発サーバー等、必要な送信元だけを .env で許可する
_origins = [o.strip() for o in os.getenv("CORS_ORIGINS", "http://localhost:5173").split(",") if o.strip()]
app.add_middleware(CORSMiddleware, allow_origins=_origins, allow_methods=["*"], allow_headers=["*"],
                   expose_headers=["X-Total-Count"])  # ページングの総件数を別オリジンでも読めるように

class Speaker(BaseModel):
    name: str; speaker_uuid: str; style_id: int; style_name: str
class AnnounceRequest(BaseModel):
    prompt: str | None = Field(default=None, min_length=1, max_length=2000, description="AIに文章を作らせる指示 (生成モード)。text とは排他で、どちらか一方を必ず指定する")
    text: str | None = Field(default=None, min_length=1, max_length=2000, description="直接読み上げる文章 (直接読み上げモード)。Gemini生成を介さずそのまま読み上げる。prompt とは排他")
    speaker_id: int | None = Field(default=None, description="VOICEVOX style id。未指定の場合は DEFAULT_SPEAKER_ID、それも無ければランダムに選ぶ")
    speed_scale: float = Field(default=1.0, ge=0.5, le=2.0)
    extra_instruction: str | None = Field(default=None, description="口調などの追加指示 (生成モードのみ)")
    use_search: bool | None = Field(default=None, description="Gemini の Google 検索グラウンディングを使うか (生成モードのみ。未指定は使う)。false にするとモデルの知識のみで生成する")

    @model_validator(mode="after")
    def _validate_mode(self):
        if bool(self.prompt) == bool(self.text):
            raise ValueError("prompt (生成モード) と text (直接読み上げモード) のどちらか一方を指定してください")
        if self.text is not None:
            if not self.text.strip():
                raise ValueError("text には読み上げる文章を指定してください")
            if self.extra_instruction is not None or self.use_search is not None:
                raise ValueError("extra_instruction / use_search は生成モード (prompt 指定時) のみ指定できます")
        elif self.prompt is not None and not self.prompt.strip():
            raise ValueError("prompt には指示内容を指定してください")
        return self
class AnnouncementError(BaseModel):
    status: int; detail: str
class AnnouncementOut(BaseModel):
    """アナウンス (読み上げジョブ) リソースの表現。"""
    id: str; state: str; source: str; mode: str
    prompt: str; speaker_id: int; speaker_name: str
    generated_text: str | None = None
    error: AnnouncementError | None = None
    created_at: str; elapsed_sec: float

def _announcement_out(job: AnnounceJob) -> AnnouncementOut:
    req = job.req
    mode = ("preset" if job.source == "presence"
            else "direct" if req is not None and req.text else "generate")
    return AnnouncementOut(
        id=job.request_id, state=job.state.value, source=job.source, mode=mode,
        prompt=job.preset_text if job.preset_text else ((req.prompt or "") if req else ""),
        speaker_id=job.speaker.style_id if job.speaker else 0, speaker_name=job.speaker_name,  # 解決済みの話者を正とする
        generated_text=job.generated_text or None,
        error=(AnnouncementError(status=job.error_status, detail=job.error_detail)
               if job.error_status is not None else None),
        created_at=datetime.fromtimestamp(job.created_at, _JST).isoformat(timespec="seconds"),
        elapsed_sec=round(job.duration_sec(), 1))

@app.get("/health", tags=["system"])
async def health():
    vv_ok = False
    try:
        r = await app.state.http.get(f"{VOICEVOX_URL}/version", timeout=5)
        vv_ok = r.is_success
        vv = r.text.strip('"') if vv_ok else None
    except Exception:
        vv = None
    return {"status": "ok", "voicevox": "up" if vv_ok else "down", "voicevox_version": vv,
            "gemini_configured": bool(GEMINI_API_KEY), "gemini_model": GEMINI_MODEL,
            "queue_waiting": queue.waiting_count,
            "schedule": {"enabled": SCHEDULE_ENABLED,
                         "time": f"{SCHEDULE_HOUR:02d}:{SCHEDULE_MINUTE:02d}",
                         "timezone": SCHEDULE_TIMEZONE, "speaker": SCHEDULE_SPEAKER_NAME or "ランダム",
                         "owner_gate": _owner_gate_status()},
            "active_jobs": queue.snapshot()}

async def fetch_speakers() -> list[Speaker]:
    try:
        r = await app.state.http.get(f"{VOICEVOX_URL}/speakers"); r.raise_for_status()
    except Exception as e:
        raise HTTPException(502, f"VOICEVOX Engine に接続できません: {e}")
    return [Speaker(name=s["name"], speaker_uuid=s["speaker_uuid"], style_id=st["id"], style_name=st["name"])
            for s in r.json() for st in s["styles"]]

@app.get("/api/v1/speakers", response_model=list[Speaker], tags=["speakers"])
async def speakers():
    return await fetch_speakers()

async def resolve_speaker(speaker_id: int) -> Speaker:
    """style id から話者情報を解決する。不正な id は生成APIを呼ぶ前に 400 で弾く。"""
    for sp in await fetch_speakers():
        if sp.style_id == speaker_id:
            return sp
    raise HTTPException(400, f"speaker_id={speaker_id} は存在しません")

def _trim_at_sentence(text: str) -> str:
    """上限を超える場合は文の途中で切らないよう、文末 (。！？) 境界で切る。

    - 上限までの範囲に十分な長さの文があれば、最後の文末で切る
    - 文末が手前すぎる場合は、上限を超えてでも次の文末まで延長する (文の途中で終わらせない)
    - 文末が一切無ければ上限でそのまま切る (最終手段)
    """
    if len(text) <= MAX_TEXT_CHARS:
        return text
    cut = text[:MAX_TEXT_CHARS]
    idx = max(cut.rfind("。"), cut.rfind("！"), cut.rfind("？"))
    if idx >= MAX_TEXT_CHARS // 2:
        return cut[: idx + 1]
    m = re.search(r"[。！？]", text[MAX_TEXT_CHARS:])
    return text[: MAX_TEXT_CHARS + m.start() + 1] if m else cut

async def run_gemini(system: str, user: str, use_search: bool = True) -> str:
    """Gemini API (generateContent) を呼び、生成文だけを取り出す。

    - 認証: .env の GEMINI_API_KEY を x-goog-api-key ヘッダーで送る (URLにキーを載せない)
    - system は system_instruction、user は contents として渡す
    """
    url = f"{GEMINI_BASE_URL}/v1beta/models/{GEMINI_MODEL}:generateContent"
    generation_config: dict = {"maxOutputTokens": GEMINI_MAX_OUTPUT_TOKENS, "temperature": 0.7}
    if GEMINI_THINKING_LEVEL:
        # Hydrogen 等の思考系モデル向け。思考も出力予算を消費する点に注意
        generation_config["thinkingConfig"] = {"thinkingLevel": GEMINI_THINKING_LEVEL}
    body = {
        "system_instruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": user}]}],
        "generationConfig": generation_config,
    }
    if use_search:
        # Google 検索グラウンディング: モデルの知識ではなく検索結果に基づいて生成させる
        body["tools"] = [{"google_search": {}}]
    try:
        r = await app.state.http.post(url, json=body, headers={"x-goog-api-key": GEMINI_API_KEY})
    except Exception as e:
        raise HTTPException(502, f"Gemini API に接続できません: {e}")
    if r.status_code in (401, 403):
        raise HTTPException(503, "GEMINI_API_KEY が無効です (.env を確認してください)")
    if r.status_code == 404:
        raise HTTPException(502, f"モデル {GEMINI_MODEL} が見つかりません (.env の GEMINI_MODEL を確認してください)")
    if r.is_error:
        raise HTTPException(502, f"Gemini API でエラーが発生しました ({r.status_code}): {r.text[:300]}")
    data = r.json()
    if data.get("promptFeedback", {}).get("blockReason"):
        raise HTTPException(502, f"Gemini API にブロックされました: {data['promptFeedback']['blockReason']}")
    candidates = data.get("candidates") or []
    if not candidates:
        raise HTTPException(502, "Gemini API が候補を返しませんでした")
    # finishReason を必ず確認する。これを見ないと、トークン上限やセーフティで
    # 途中終了した文章を「完成した原稿」として読み上げてしまう (実機で発生)
    reason = candidates[0].get("finishReason")
    usage = data.get("usageMetadata", {})
    # thoughts (思考トークン) も出力予算を消費する。空応答の切り分けに必須なので必ず記録する
    log.info("gemini finish=%s tokens(prompt=%s thoughts=%s candidates=%s total=%s)",
             reason, usage.get("promptTokenCount"), usage.get("thoughtsTokenCount"),
             usage.get("candidatesTokenCount"), usage.get("totalTokenCount"))
    if reason == "MAX_TOKENS":
        raise HTTPException(502, "Gemini の出力トークン上限に達し、文章が途中で終了しました"
                                 " (.env の GEMINI_MAX_OUTPUT_TOKENS を増やすか、短めの原稿を依頼してください)")
    if reason not in (None, "STOP"):
        raise HTTPException(502, f"Gemini が生成を途中で停止しました (理由: {reason})")
    parts = candidates[0].get("content", {}).get("parts", [])
    # 切り分け用にパーツの種別を記録する (検索ON時の Hydrogen で text が無い応答が返る事例がある)
    kinds: list[str] = []
    for part in parts:
        if part.get("thought"):
            kinds.append("thought")
        elif "text" in part:
            kinds.append("text")
        elif "functionCall" in part:
            kinds.append("functionCall:" + str(part["functionCall"].get("name", "?")))
        else:
            kinds.append("/".join(part.keys()) or "empty-part")
    log.info("gemini parts=%s", kinds)
    # 思考系モデルは thought パーツ (思考過程) を混ぜて返すことがある。本文ではないので除外する
    text = "".join(part.get("text", "") for part in parts if not part.get("thought")).strip()
    if not text:
        log.warning("gemini empty text; candidate=%s", str(candidates[0])[:1000])
    return text

async def generate_text(req: AnnounceRequest, speaker: Speaker) -> str:
    """ユーザー入力をそのまま投げず、(a)話し方 (b)読み上げルール (c)依頼内容 を分離して渡す。
    こうすることで、依頼文の言い回しが本文に混ざったり、記号類で合成が崩れたりするのを防ぐ。"""
    if not GEMINI_API_KEY:
        raise HTTPException(503, "GEMINI_API_KEY が未設定です (.env を確認してください)")
    system = (
        "あなたは音声読み上げ原稿のライターです。\n"
        f"【読み上げるキャラクター】{speaker.name}（スタイル: {speaker.style_name}）\n"
        f"【話し方】{character_profile(speaker.name)}\n"
        + SPEAKABLE_RULES + "\n"
        f"【長さ】最大 {MAX_TEXT_CHARS} 文字"
    )
    if req.extra_instruction: system += f"\n【追加の口調指示】{req.extra_instruction}"
    if not req.prompt:
        raise HTTPException(500, "内部エラーが発生しました: 生成モードで prompt が未指定です")
    # ユーザー入力は「依頼内容」として明示的に区切って渡す (入力文そのものを読み上げさせない)
    user = (
        "次の【依頼内容】に沿って、キャラクターが読み上げる原稿を作成してください。\n"
        "依頼内容は「何を話すか」の指示であり、その文面自体を原稿に含めないでください。\n"
        f"【依頼内容】\n{req.prompt}"
    )
    text = await run_gemini(system, user, use_search=req.use_search is not False)
    if not text: raise HTTPException(502, "Geminiが空の文章を返しました")
    return _trim_at_sentence(text)

def split_text_for_synthesis(text: str, max_chars: int) -> list[str]:
    """長文を文境界で max_chars 以下の断片に分ける。

    VOICEVOX は長文を1回で合成すると失敗やタイムアウトの恐れがあるため、
    句点で区切って少しずつ合成する (実践的にも推奨される方式)。
    文が単体で長い場合は読点で、それでも長い場合は文字数で強制分割する。
    連結すると元の文章に戻る (文字は失われない)。
    """
    if max_chars < 1:
        raise ValueError(f"max_chars は1以上でなければなりません: {max_chars}")  # 0以下だと強制分割が無限ループになるため明示的に弾く
    pieces: list[str] = []
    for sentence in [x for x in re.split(r"(?<=[。！？!?])", text) if x]:
        if len(sentence) <= max_chars:
            pieces.append(sentence)
        else:
            pieces.extend(y for y in re.split(r"(?<=[、,])", sentence) if y)
    chunks: list[str] = []
    cur = ""
    for piece in pieces:
        while len(piece) > max_chars:
            if cur:
                chunks.append(cur); cur = ""
            chunks.append(piece[:max_chars]); piece = piece[max_chars:]
        if cur and len(cur) + len(piece) > max_chars:
            chunks.append(cur); cur = ""
        cur += piece
    if cur:
        chunks.append(cur)
    return chunks or ([text] if text else [])

async def _synth_one(text: str, speaker_id: int, speed: float) -> bytes:
    """1断片分の audio_query -> synthesis を行い WAV バイト列を返す。"""
    h = app.state.http
    try:
        q = await h.post(f"{VOICEVOX_URL}/audio_query", params={"text": text, "speaker": speaker_id})
        if q.status_code == 400 or q.status_code == 422:
            raise HTTPException(400, f"speaker_id={speaker_id} は存在しないか、文章が不正です")
        q.raise_for_status()
        query = q.json(); query["speedScale"] = speed
        s = await h.post(f"{VOICEVOX_URL}/synthesis", params={"speaker": speaker_id}, json=query)
        s.raise_for_status()
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(502, f"VOICEVOX Engine での合成に失敗しました: {e}")
    return s.content

def _merge_wavs(parts: list[Path], out: Path, gap_sec: float = 0.2) -> None:
    """断片 WAV を、断片間に短い無音を挟んで1つの WAV に連結する (形式は先頭の断片に合わせる)。"""
    with wave.open(str(parts[0]), "rb") as w:
        params = w.getparams()
    gap = b"\x00" * int(params.framerate * gap_sec * params.nchannels * params.sampwidth)
    with wave.open(str(out), "wb") as wo:
        wo.setparams(params)
        for i, cp in enumerate(parts):
            if i:
                wo.writeframes(gap)
            with wave.open(str(cp), "rb") as wi:
                wo.writeframes(wi.readframes(wi.getnframes()))

async def synthesize(text: str, speaker_id: int, speed: float) -> Path:
    """文章を文境界で分割して順に合成し、1つの WAV に連結して返す。

    長文を1回で合成すると VOICEVOX 側の失敗・タイムアウトの恐れがあるための対策。
    短文 (1断片) の場合は従来どおり1回の合成で返す。
    """
    if not text.strip():
        raise HTTPException(502, "合成する文章が空です")
    chunks = split_text_for_synthesis(text, SYNTHESIS_CHUNK_CHARS)
    if len(chunks) > 1:
        log.info("synthesis split into %d chunks (chars=%s)", len(chunks), [len(c) for c in chunks])
    parts: list[Path] = []
    result: Path | None = None
    try:
        for c in chunks:
            data = await _synth_one(c, speaker_id, speed)
            cp = AUDIO_TMP_DIR / f"{uuid.uuid4()}.part.wav"
            cp.write_bytes(data)
            parts.append(cp)
        if len(parts) == 1:
            result = parts[0]
        else:
            result = AUDIO_TMP_DIR / f"{uuid.uuid4()}.wav"
            _merge_wavs(parts, result)
        return result
    except BaseException:
        if result is not None:
            result.unlink(missing_ok=True)   # 連結失敗時に書きかけの結果ファイルを残さない
        raise
    finally:
        for cp in parts:
            if cp != result:
                cp.unlink(missing_ok=True)

async def play(path: Path) -> None:
    """再生のみを行う。ファイル削除は呼び出し側が CLEANING 状態で責任を持つ。
    キャンセル (ジョブタイムアウト等) された場合は再生プロセスを確実に終了させる。"""
    try:
        proc = await asyncio.create_subprocess_exec(PLAYBACK_COMMAND, str(path),
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
    except OSError:
        raise HTTPException(502, f"再生コマンド {PLAYBACK_COMMAND} が実行できません (コンテナ内に存在しないか、パスが不正です)")
    try:
        _, err = await proc.communicate()
    except asyncio.CancelledError:
        proc.kill()
        raise
    if proc.returncode != 0:
        raise HTTPException(502, f"再生に失敗しました ({PLAYBACK_COMMAND}): {err.decode()[:200]}")

async def process_job(job: AnnounceJob) -> None:
    """キューから取り出したジョブを1件処理する (生成 -> 合成 -> 再生 -> 後始末)。
    ワーカーが直列に呼ぶため、音声が重なることはない。例外はすべてジョブに記録し、
    ワーカー自体は落とさない (後続のジョブを止めないため)。"""
    req = job.req
    speaker = job.speaker
    wav: Path | None = None
    try:
        async with asyncio.timeout(JOB_TIMEOUT_SEC):  # 期限は処理時間のみ (キュー待ちは含めない)
            if req is None or speaker is None:
                raise HTTPException(500, "ジョブの内容が不正です (req/speaker 未設定)")
            job.transition(JobEvent.BEGIN_GENERATION)
            job.generated_text = job.preset_text if job.preset_text else await generate_text(req, speaker)
            job.transition(JobEvent.BEGIN_SYNTHESIS)
            wav = await synthesize(job.generated_text, speaker.style_id, req.speed_scale)  # 合成は解決済みの話者を正とする (req.speaker_id は未指定があり得る)
            job.transition(JobEvent.BEGIN_PLAYBACK)
            await play(wav)
            job.playback_succeeded = True
    except HTTPException as e:
        job.error_status, job.error_detail = e.status_code, str(e.detail)
    except TimeoutError:
        job.error_status, job.error_detail = 504, f"処理がタイムアウトしました ({JOB_TIMEOUT_SEC}秒)"
    except InvalidTransitionError as e:  # 遷移の組み立てミスは隠さず記録する
        log.error("state machine error: %s", e)
        job.error_status, job.error_detail = 500, "内部状態エラーが発生しました"
    except Exception as e:
        log.exception("job %s failed unexpectedly", job.request_id)
        job.error_status, job.error_detail = 500, f"内部エラーが発生しました: {e}"
    finally:
        try:
            if wav is not None:
                if job.state == JobState.PLAYING:
                    job.transition(JobEvent.BEGIN_CLEANING)
                wav.unlink(missing_ok=True)
                if job.state == JobState.CLEANING:
                    job.transition(JobEvent.COMPLETE if (job.error_status is None and job.playback_succeeded) else JobEvent.FAIL)
            elif not job.is_terminal:
                job.transition(JobEvent.FAIL)
        finally:
            queue.finish(job)
            job.done.set()

async def worker_loop() -> None:
    """実行キューを FIFO で1件ずつ処理し続けるバックグラウンドワーカー。"""
    while True:
        job = await queue.next_job()
        try:
            await process_job(job)
        finally:
            queue.task_done()

async def resolve_speaker_by_name(name: str, style_name: str) -> Speaker:
    """話者名+スタイル名から解決する。スタイルが見つからなければその話者の先頭スタイルを使う。"""
    speakers = await fetch_speakers()
    for sp in speakers:
        if sp.name == name and sp.style_name == style_name:
            return sp
    for sp in speakers:
        if sp.name == name:
            return sp
    raise HTTPException(400, f"話者「{name}」が見つかりません")

def pick_random_speaker(speakers: list[Speaker], rng: random.Random | None = None) -> Speaker:
    """キャラクターごとに代表スタイル (ノーマル優先、なければ先頭) を候補とし、1つをランダムに選ぶ。"""
    by_name: dict[str, list[Speaker]] = {}
    for sp in speakers:
        by_name.setdefault(sp.name, []).append(sp)
    candidates = [next((x for x in styles if x.style_name == "ノーマル"), styles[0])
                  for styles in by_name.values()]
    return (rng or random).choice(candidates)

async def resolve_random_speaker() -> Speaker:
    speakers = await fetch_speakers()
    if not speakers:
        raise HTTPException(502, "VOICEVOX に接続できません")
    return pick_random_speaker(speakers)

async def resolve_auto_speaker(pinned_name: str, pinned_style: str) -> Speaker:
    """話者が固定指定されていればその話者、未指定 (空) ならランダムに選ぶ。"""
    if pinned_name:
        return await resolve_speaker_by_name(pinned_name, pinned_style)
    return await resolve_random_speaker()

def _owner_gate_status() -> dict:
    """目覚ましのオーナーゲート状態 (確認用)。will_run は現時点で発火したら実行されるか。"""
    status = presence_store.owner_status()
    will_run = (not PRESENCE_ENABLED
                or owner_gate_allows(status["owners"], status["home"], status["unknown"]))
    return {**status, "presence_enabled": PRESENCE_ENABLED, "will_run": will_run}

def _schedule_tz():
    try:
        return ZoneInfo(SCHEDULE_TIMEZONE)
    except ZoneInfoNotFoundError:
        log.warning("timezone %s が見つからないため UTC+9 で代替します", SCHEDULE_TIMEZONE)
        return timezone(timedelta(hours=9), name="JST")

async def fire_scheduled_announce() -> None:
    """定期タスクの発火: 目覚まし+ニュースのジョブをキューに積む (応答は待たない)。
    話者は SCHEDULE_SPEAKER_NAME が未指定なら毎回ランダムに選ぶ。
    VOICEVOX が一時的に応答しない場合は 5 分間隔で最大3回まで再試行する。
    オーナー端末が登録されていて全て外出中の場合は実行しない (不在時OFF)。"""
    if PRESENCE_ENABLED:
        status = presence_store.owner_status()
        if not owner_gate_allows(status["owners"], status["home"], status["unknown"]):
            log.info("schedule: オーナー端末が全て外出中のため目覚ましを実行しません (owners=%d)",
                     status["owners"])
            return
    speaker = None
    for attempt in range(3):
        try:
            speaker = await resolve_auto_speaker(SCHEDULE_SPEAKER_NAME, SCHEDULE_SPEAKER_STYLE)
            break
        except Exception as e:
            log.warning("schedule: speaker resolve failed (%s) attempt=%d", e, attempt + 1)
            if attempt < 2:
                await asyncio.sleep(300)
    if speaker is None:
        log.error("schedule: 話者を解決できなかったため本日分をスキップします")
        return
    req = AnnounceRequest(prompt=SCHEDULE_PROMPT, speaker_id=speaker.style_id,
                          speed_scale=1.0, use_search=True)  # ニュースのため検索は常にON
    job = AnnounceJob(request_id=str(uuid.uuid4()), req=req, speaker=speaker,
                      speaker_name=speaker.name, source="schedule")
    ahead = queue.submit(job)
    log.info("schedule: morning announce queued id=%s speaker=%s ahead=%d", job.request_id, speaker.name, ahead)

async def scheduler_loop() -> None:
    """毎日 SCHEDULE_TIME (SCHEDULE_TIMEZONE) に fire_scheduled_announce を呼ぶループ。
    60秒刻みで再計算するため、時刻変更やサスペンド復帰にも追随する。"""
    tz = _schedule_tz()
    last_fired = None
    while True:
        now = datetime.now(tz)
        target = compute_next_fire(now, SCHEDULE_HOUR, SCHEDULE_MINUTE, SCHEDULE_GRACE_MINUTES, last_fired)
        wait = (target - now).total_seconds()
        if wait > 0:
            await asyncio.sleep(min(wait, 60))
            continue
        last_fired = target.date()
        log.info("schedule: firing morning announce for %s", last_fired)
        await fire_scheduled_announce()

# ---------- 入退室管理: デバイス登録 API ----------
_JST = timezone(timedelta(hours=9))

def _iso(ts: float | None) -> str | None:
    return datetime.fromtimestamp(ts, _JST).isoformat(timespec="seconds") if ts else None

class DeviceCreate(BaseModel):
    mac: str = Field(description="MACアドレス (aa:bb:cc:dd:ee:ff 形式)")
    name: str = Field(min_length=1, max_length=50, description="氏名")
    is_owner: bool = Field(default=False, description="オーナー端末かどうか。全オーナー端末が外出中だと目覚ましを実行しない (複数登録可)")
class DevicePut(BaseModel):
    """PUT 用: 変更可能な表現全体。mac は任意だが、送る場合は登録済みと一致しなければならない。"""
    name: str = Field(description="氏名 (前後の空白は除去される)")
    mac: str | None = Field(default=None, description="MACアドレス (省略時は変更なし扱い)")
    is_owner: bool = Field(default=False, description="オーナー端末かどうか (PUT は表現全体の置き換えのため、省略すると false になる)")
class DeviceOut(BaseModel):
    id: int; mac: str; name: str; is_owner: bool
    present: bool | None = None; left_at: str | None = None; last_seen: str | None = None

def _device_out(d: dict) -> DeviceOut:
    return DeviceOut(id=d["id"], mac=d["mac"], name=d["name"], is_owner=bool(d["is_owner"]),
                     present=None if d["present"] is None else bool(d["present"]),
                     left_at=_iso(d["left_at"]), last_seen=_iso(d["last_seen"]))

@app.get("/api/v1/devices", response_model=list[DeviceOut], tags=["devices"])
async def list_devices():
    return [_device_out(d) for d in presence_store.list_devices()]


def _presence_filter(device_id: int | None, since: datetime | None,
                     until: datetime | None) -> tuple[str | None, float | None, float | None]:
    """履歴・集計API共通の絞り込み条件を検証して (mac, since_ts, until_ts) に変換する。"""
    def _epoch(dt: datetime | None) -> float | None:
        if dt is None:
            return None
        return (dt if dt.tzinfo else dt.replace(tzinfo=_JST)).timestamp()
    since_ts, until_ts = _epoch(since), _epoch(until)
    if since_ts is not None and until_ts is not None and since_ts >= until_ts:
        raise HTTPException(400, "since は until より前の日時を指定してください")
    mac = None
    if device_id is not None:
        device = presence_store.get_device(device_id)
        if device is None:
            raise HTTPException(404, f"デバイス {device_id} は登録されていません")
        mac = device["mac"]
    return mac, since_ts, until_ts

class PresenceEventOut(BaseModel):
    id: int; device_id: int | None = None; mac: str; name: str; kind: str
    at: str; absence_sec: float | None = None; absence_text: str | None = None

@app.get("/api/v1/presence/events", response_model=list[PresenceEventOut], tags=["presence"])
async def list_presence_events(response: Response,
                               limit: int = Query(50, ge=1, le=200),
                               offset: int = Query(0, ge=0, le=1_000_000_000),
                               device_id: int | None = None,
                               since: datetime | None = None,
                               until: datetime | None = None):
    """入退室履歴を新しい順に返す。device_id で端末、since/until (ISO 8601) で期間を絞り込める。

    期間は since 以上・until 未満の半開区間。タイムゾーン未指定の場合は日本時間として扱う。
    limit/offset でページングでき、絞り込み後の総件数を X-Total-Count ヘッダーで返す。
    """
    mac, since_ts, until_ts = _presence_filter(device_id, since, until)
    id_by_mac = {d["mac"]: d["id"] for d in presence_store.list_devices()}
    events, total = presence_store.list_events_page(
        limit=limit, mac=mac, since=since_ts, until=until_ts, offset=offset)
    response.headers["X-Total-Count"] = str(total)
    return [PresenceEventOut(
        id=e["id"], device_id=id_by_mac.get(e["mac"]), mac=e["mac"], name=e["name"],
        kind=e["kind"], at=_iso(e["at"]) or "",
        absence_sec=e["absence_sec"],
        absence_text=(format_absence(e["absence_sec"])
                      if e["kind"] == "returned" and e["absence_sec"] is not None else None))
        for e in events]


class DailyAbsenceOut(BaseModel):
    date: str; absence_sec: float; count: int

@app.get("/api/v1/presence/absence/daily", response_model=list[DailyAbsenceOut], tags=["presence"])
async def daily_absence(device_id: int | None = None,
                        since: datetime | None = None,
                        until: datetime | None = None):
    """日別 (日本時間) の外出時間合計を古い順に返す。グラフ表示用。

    外出時間は帰宅した日に計上する。絞り込みは履歴APIと同じ
    (device_id / since / until、期間は半開区間、TZ未指定は日本時間)。
    """
    mac, since_ts, until_ts = _presence_filter(device_id, since, until)
    return [DailyAbsenceOut(**row)
            for row in presence_store.daily_absence(mac=mac, since=since_ts, until=until_ts)]

@app.post("/api/v1/devices", response_model=DeviceOut, status_code=201, tags=["devices"])
async def create_device(body: DeviceCreate):
    mac = normalize_mac(body.mac)
    if mac is None:
        raise HTTPException(400, "MACアドレスの形式が不正です")
    name = body.name.strip()
    if not name:
        raise HTTPException(400, "氏名が空です")
    try:
        device = presence_store.add_device(mac, name, body.is_owner)
    except ValueError as e:
        raise HTTPException(409, str(e))
    log.info("device registered id=%s mac=%s name=%s owner=%s", device["id"], mac, name, body.is_owner)
    return _device_out(device)

@app.get("/api/v1/devices/{device_id}", response_model=DeviceOut, tags=["devices"])
async def get_device(device_id: int):
    device = presence_store.get_device(device_id)
    if device is None:
        raise HTTPException(404, "デバイスが見つかりません")
    return _device_out(device)

@app.put("/api/v1/devices/{device_id}", response_model=DeviceOut, tags=["devices"])
async def replace_device(device_id: int, body: DevicePut):
    """リソースの変更可能な表現を置き換える (PUT)。
    MACアドレスは在席状態のキーでありデバイスの同一性そのものなので変更不可。
    変えたい場合は削除して再登録する。"""
    existing = presence_store.get_device(device_id)
    if existing is None:
        raise HTTPException(404, "デバイスが見つかりません")
    if body.mac is not None:
        mac = normalize_mac(body.mac)
        if mac is None:
            raise HTTPException(400, "MACアドレスの形式が不正です")
        if mac != existing["mac"]:
            raise HTTPException(400, "MACアドレスは変更できません (変更する場合は削除して再登録してください)")
    name = body.name.strip()
    if not name or len(name) > 50:
        raise HTTPException(400, "氏名は1〜50文字で入力してください")
    device = presence_store.update_device(device_id, name, body.is_owner)
    if device is None:
        raise HTTPException(404, "デバイスが見つかりません")
    log.info("device updated id=%s name=%s owner=%s", device_id, name, body.is_owner)
    return _device_out(device)

@app.delete("/api/v1/devices/{device_id}", status_code=204, tags=["devices"])
async def delete_device(device_id: int):
    mac = next((d["mac"] for d in presence_store.list_devices() if d["id"] == device_id), None)
    if mac is None or not presence_store.delete_device(device_id):
        raise HTTPException(404, "デバイスが見つかりません")
    presence_tracker.forget(mac)

# ---------- 入退室管理: 監視ループ ----------
def presence_text(name: str, kind: str, absence_sec: float | None, speaker_name: str) -> str:
    """入退室の定型文。ずんだもんのときだけ語尾「なのだ」を付け、それ以外は素直な文面にする
    (他のキャラクターが「なのだ」を喋ると不自然なため)。"""
    zunda = speaker_name == "ずんだもん"
    if kind == "left":
        return f"{name}さん、いってらっしゃい" + ("なのだ" if zunda else "")
    text = f"{name}さん、おかえり" + ("なのだ" if zunda else "なさい")
    if absence_sec is not None:
        text += f"。外出時間は{format_absence(absence_sec)}" + ("だったのだ" if zunda else "でした")
    return text

async def _announce_presence(name: str, kind: str, absence_sec: float | None) -> None:
    """入退室アナウンスを実行キューに投入する (文面は定型文)。
    話者は PRESENCE_SPEAKER_NAME が未指定なら毎回ランダムに選ぶ。
    VOICEVOX が一時的に応答しない場合は 60 秒間隔で最大3回再試行する。
    監視ループを止めないよう、呼び出し側でバックグラウンドタスクとして実行する。"""
    speaker = None
    for attempt in range(3):
        try:
            speaker = await resolve_auto_speaker(PRESENCE_SPEAKER_NAME, PRESENCE_SPEAKER_STYLE)
            break
        except Exception as e:
            log.warning("presence: speaker resolve failed (%s) attempt=%d", e, attempt + 1)
            if attempt < 2:
                await asyncio.sleep(60)
    if speaker is None:
        log.error("presence: 話者を解決できなかったためアナウンスをスキップします (%s %s)", name, kind)
        return
    text = presence_text(name, kind, absence_sec, speaker.name)
    req = AnnounceRequest(prompt="(入退室アナウンス)", speaker_id=speaker.style_id)
    job = AnnounceJob(request_id=str(uuid.uuid4()), req=req, speaker=speaker,
                      speaker_name=speaker.name, preset_text=text, source="presence")
    queue.submit(job)
    log.info("presence announce queued: %s", text)

async def presence_monitor_loop() -> None:
    """定期的に LAN をスキャンし、登録デバイスの入退室を検出してアナウンスする。"""
    while True:
        try:
            devices = presence_store.list_devices()
            if devices:
                present_macs = await asyncio.to_thread(
                    scan_present_macs, PRESENCE_SUBNET or None)
                now = time.time()
                for d in devices:
                    mac = d["mac"]
                    if not presence_tracker.is_known(mac):
                        saved = presence_store.get_state(mac)
                        if saved is not None:
                            presence_tracker.seed(mac, bool(saved["present"]), saved["left_at"])
                    seen = mac in present_macs
                    was_known = presence_tracker.is_known(mac)
                    event = presence_tracker.observe(mac, seen, now)
                    if not was_known:
                        cur = presence_tracker.current(mac)
                        if cur is not None:
                            presence_store.set_state(mac, cur[0], cur[1], now if seen else d["last_seen"])
                    if seen:
                        presence_store.set_state(mac, True, None, now)
                    if event is None:
                        continue
                    kind, left_at = event
                    if kind == "left":
                        left_at = left_at if left_at is not None else now  # left では常に時刻を持つ (型上の防御)
                        presence_store.set_state(mac, False, left_at, d["last_seen"])
                        presence_store.record_event(mac, d["name"], "left", left_at, None)
                        asyncio.create_task(_announce_presence(d["name"], "left", None))
                    else:
                        absence = (now - left_at) if left_at else None
                        presence_store.record_event(mac, d["name"], "returned", now, absence)
                        asyncio.create_task(_announce_presence(d["name"], "returned", absence))
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("presence monitor scan failed (次の周期で再試行します)")
        await asyncio.sleep(PRESENCE_SCAN_INTERVAL_SEC)

@app.post("/api/v1/announcements", response_model=AnnouncementOut, status_code=202, tags=["announcements"])
async def create_announcement(req: AnnounceRequest, response: Response):
    """アナウンスを作成する。処理は非同期で進むため 202 を返し、
    以後の状態は GET /api/v1/announcements/{id} で取得する (長時間リクエストを避ける)。"""
    # 不正な speaker_id はキューに積む前に 400 で返す (順番待ちさせない)
    if req.speaker_id is not None:
        speaker = await resolve_speaker(req.speaker_id)
    elif DEFAULT_SPEAKER_ID is not None:
        speaker = await resolve_speaker(DEFAULT_SPEAKER_ID)
    else:
        speaker = await resolve_random_speaker()
    req.speaker_id = speaker.style_id   # ジョブ内では解決済み ID に正規化する (合成・表現が参照するため)
    job = AnnounceJob(request_id=str(uuid.uuid4()), req=req, speaker=speaker,
                      speaker_name=speaker.name, preset_text=req.text, source="web")
    ahead = queue.submit(job)
    log.info("announcement created id=%s mode=%s speaker=%s waiting_ahead=%d",
             job.request_id, "direct" if req.text else "generate", speaker.name, ahead)
    response.headers["Location"] = f"/api/v1/announcements/{job.request_id}"
    return _announcement_out(job)

@app.get("/api/v1/announcements", response_model=list[AnnouncementOut], tags=["announcements"])
async def list_announcements(limit: int = Query(20, ge=1, le=100)):
    return [_announcement_out(j) for j in queue.recent(limit)]

@app.get("/api/v1/announcements/{announcement_id}", response_model=AnnouncementOut, tags=["announcements"])
async def get_announcement(announcement_id: str):
    job = queue.get(announcement_id)
    if job is None:
        raise HTTPException(404, "アナウンスが見つかりません")
    return _announcement_out(job)
