"""VOICEVOX Agent API: プロンプト -> Gemini API で文章生成 -> VOICEVOX で音声合成
-> サーバー接続スピーカーで再生 -> 再生完了後に音声ファイルを削除する。

Swagger UI : /docs   OpenAPI JSON: /openapi.json
再生はサーバー側で行う (ブラウザ再生ではタブを閉じた時点で完了/削除を保証できないため)。
削除は try/finally で保証し、再生失敗時もファイルは残さない。

モジュール構成:
  config.py    環境変数からの設定読み込み (Settings)
  runtime.py   実行時依存の束 (Runtime)。lifespan で生成し各所へ渡す
  schemas.py   API のリクエスト/レスポンスモデル
  prompts.py   話し方プロファイル・読み上げルール・定型文
  services/    生成・合成・再生・話者解決・ワーカー・スケジューラ・入退室監視
  routes/      HTTP エンドポイント (announcements / devices)
  state_machine.py  アナウンスジョブの状態機械とキュー
依存方向は routes -> services -> 外部。config/schemas/prompts は誰からも参照可。
"""
import asyncio
import logging
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.routes import announcements, devices
from app.runtime import Runtime
from app.services.presence import PresenceMonitor, PresenceStore, PresenceTracker
from app.services.scheduler import SchedulerService
from app.services.worker import AnnounceWorker
from app.state_machine import AnnounceQueue

log = logging.getLogger("voicevox_agent")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

@asynccontextmanager
async def lifespan(app: FastAPI):
    settings.audio_tmp_dir.mkdir(parents=True, exist_ok=True)
    for leftover in settings.audio_tmp_dir.glob("*.wav"):  # 前回異常終了時の残留ファイルを掃除
        leftover.unlink(missing_ok=True)
    # キューはイベントループに紐づく asyncio.Queue を内包するため、import 時ではなく
    # lifespan (アプリのイベントループ上) で生成する。依存は Runtime に束ねて
    # サービスとルートへ明示的に渡す (モジュールグローバルに状態を持たない)。
    runtime = Runtime(
        settings=settings,
        http=httpx.AsyncClient(timeout=120, trust_env=False),
        queue=AnnounceQueue(),
        presence_store=PresenceStore(settings.presence_db_path),
        presence_tracker=PresenceTracker(settings.presence_leave_aging_sec,
                                         settings.presence_return_confirm_scans),
    )
    app.state.runtime = runtime
    app.state.queue = runtime.queue
    app.state.http = runtime.http
    app.state.worker = asyncio.create_task(AnnounceWorker(runtime).run())  # キューを順に処理するワーカー
    app.state.scheduler = (asyncio.create_task(SchedulerService(runtime).run())
                           if settings.schedule_enabled else None)
    app.state.presence = (asyncio.create_task(PresenceMonitor(runtime).run())
                          if settings.presence_enabled else None)
    if settings.presence_enabled:
        log.info("presence monitor enabled: interval=%ds leave_aging=%gs return_confirm=%d db=%s",
                 settings.presence_scan_interval_sec, settings.presence_leave_aging_sec,
                 settings.presence_return_confirm_scans, settings.presence_db_path)
    if settings.schedule_enabled:
        owners = runtime.presence_store.owner_status()["owners"]
        log.info("schedule enabled: daily %02d:%02d (%s) speaker=%s owner_devices=%d%s",
                 settings.schedule_hour, settings.schedule_minute, settings.schedule_timezone,
                 settings.schedule_speaker_name or "ランダム", owners,
                 " (全オーナー外出時は目覚ましOFF)" if owners and settings.presence_enabled else "")
    yield
    app.state.worker.cancel()
    if app.state.scheduler:
        app.state.scheduler.cancel()
    if app.state.presence:
        app.state.presence.cancel()
    await runtime.http.aclose()

app = FastAPI(title="VOICEVOX Agent API", version="2.18.0", lifespan=lifespan,
              description="プロンプトから文章を生成し、VOICEVOXで合成してサーバーのスピーカーで再生するAPI")
# CORSは同一オリジン配信 (nginx中継) では不要。Vite開発サーバー等、必要な送信元だけを .env で許可する
app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins, allow_methods=["*"], allow_headers=["*"],
                   expose_headers=["X-Total-Count"])  # ページングの総件数を別オリジンでも読めるように
app.include_router(announcements.router)
app.include_router(devices.router)
