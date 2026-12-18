"""アナウンス・話者・ヘルスチェックのエンドポイント。"""
import logging
import uuid
from datetime import datetime

from fastapi import APIRouter, HTTPException, Query, Request, Response

from app.schemas import JST, AnnouncementError, AnnouncementOut, AnnounceRequest, Speaker
from app.services.errors import AnnounceError
from app.services.scheduler import SchedulerService
from app.services.speakers import SpeakerService
from app.state_machine import AnnounceJob

log = logging.getLogger("voicevox_agent")
router = APIRouter()

def _announcement_out(job: AnnounceJob) -> AnnouncementOut:
    # mode と prompt の判定はジョブ投入時点で確定済み。ここでは再判定しない
    return AnnouncementOut(
        id=job.request_id, state=job.state.value, source=job.source, mode=job.mode.value,
        prompt=job.display_prompt,
        speaker_id=job.speaker.style_id if job.speaker else 0, speaker_name=job.speaker_name,  # 解決済みの話者を正とする
        generated_text=job.generated_text or None,
        error=(AnnouncementError(status=job.error_status, detail=job.error_detail)
               if job.error_status is not None else None),
        created_at=datetime.fromtimestamp(job.created_at, JST).isoformat(timespec="seconds"),
        elapsed_sec=round(job.duration_sec(), 1))

@router.get("/health", tags=["system"])
async def health(request: Request):
    runtime = request.app.state.runtime
    vv_ok = False
    try:
        r = await runtime.http.get(f"{runtime.settings.voicevox_url}/version", timeout=5)
        vv_ok = r.is_success
        vv = r.text.strip('"') if vv_ok else None
    except Exception:
        vv = None
    return {"status": "ok", "voicevox": "up" if vv_ok else "down", "voicevox_version": vv,
            "gemini_configured": bool(runtime.settings.gemini_api_key), "gemini_model": runtime.settings.gemini_model,
            "queue_waiting": runtime.queue.waiting_count,
            "schedule": {"enabled": runtime.settings.schedule_enabled,
                         "time": f"{runtime.settings.schedule_hour:02d}:{runtime.settings.schedule_minute:02d}",
                         "timezone": runtime.settings.schedule_timezone, "speaker": runtime.settings.schedule_speaker_name or "ランダム",
                         "owner_gate": SchedulerService(runtime).owner_gate_status()},
            "active_jobs": runtime.queue.snapshot()}

@router.get("/api/v1/speakers", response_model=list[Speaker], tags=["speakers"])
async def speakers(request: Request):
    try:
        return await SpeakerService(request.app.state.runtime).fetch_speakers()
    except AnnounceError as e:  # サービス層の判定をHTTPへ変換するのは境界の責務
        raise HTTPException(e.status, e.detail)

@router.post("/api/v1/announcements", response_model=AnnouncementOut, status_code=202, tags=["announcements"])
async def create_announcement(request: Request, req: AnnounceRequest, response: Response):
    """アナウンスを作成する。処理は非同期で進むため 202 を返し、
    以後の状態は GET /api/v1/announcements/{id} で取得する (長時間リクエストを避ける)。"""
    runtime = request.app.state.runtime
    # 不正な speaker_id はキューに積む前に 400 で返す (順番待ちさせない)
    try:
        if req.speaker_id is not None:
            speaker = await SpeakerService(runtime).resolve_speaker(req.speaker_id)
        elif runtime.settings.default_speaker_id is not None:
            speaker = await SpeakerService(runtime).resolve_speaker(runtime.settings.default_speaker_id)
        else:
            speaker = await SpeakerService(runtime).resolve_random_speaker()
    except AnnounceError as e:
        raise HTTPException(e.status, e.detail)
    req.speaker_id = speaker.style_id   # ジョブ内では解決済み ID に正規化する (合成・表現が参照するため)
    job = AnnounceJob(request_id=str(uuid.uuid4()), req=req, speaker=speaker,
                      speaker_name=speaker.name, preset_text=req.text, source="web")
    ahead = runtime.queue.submit(job)
    log.info("announcement created id=%s mode=%s speaker=%s waiting_ahead=%d",
             job.request_id, job.mode.value, speaker.name, ahead)
    response.headers["Location"] = f"/api/v1/announcements/{job.request_id}"
    return _announcement_out(job)

@router.get("/api/v1/announcements", response_model=list[AnnouncementOut], tags=["announcements"])
async def list_announcements(request: Request, limit: int = Query(20, ge=1, le=100)):
    return [_announcement_out(j) for j in request.app.state.runtime.queue.recent(limit)]

@router.get("/api/v1/announcements/{announcement_id}", response_model=AnnouncementOut, tags=["announcements"])
async def get_announcement(request: Request, announcement_id: str):
    job = request.app.state.runtime.queue.get(announcement_id)
    if job is None:
        raise HTTPException(404, "アナウンスが見つかりません")
    return _announcement_out(job)
