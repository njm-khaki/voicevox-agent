"""デバイス登録・入退室履歴・日別外出集計のエンドポイント。"""
from __future__ import annotations
import logging
from datetime import datetime

from fastapi import APIRouter, HTTPException, Query, Request, Response

from app.prompts import format_absence
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.runtime import Runtime
from app.schemas import (JST, DailyAbsenceOut, DeviceCreate, DeviceOut, DevicePut,
                         PresenceEventOut)
from app.services.presence import normalize_mac

log = logging.getLogger("voicevox_agent")
router = APIRouter()

def _iso(ts: float | None) -> str | None:
    return datetime.fromtimestamp(ts, JST).isoformat(timespec="seconds") if ts else None

def _device_out(d: dict) -> DeviceOut:
    return DeviceOut(id=d["id"], mac=d["mac"], name=d["name"], is_owner=bool(d["is_owner"]),
                     present=None if d["present"] is None else bool(d["present"]),
                     left_at=_iso(d["left_at"]), last_seen=_iso(d["last_seen"]))

@router.get("/api/v1/devices", response_model=list[DeviceOut], tags=["devices"])
async def list_devices(request: Request):
    return [_device_out(d) for d in request.app.state.runtime.presence_store.list_devices()]

def _presence_filter(runtime: Runtime, device_id: int | None, since: datetime | None,
                     until: datetime | None) -> tuple[str | None, float | None, float | None]:
    """履歴・集計API共通の絞り込み条件を検証して (mac, since_ts, until_ts) に変換する。"""
    def _epoch(dt: datetime | None) -> float | None:
        if dt is None:
            return None
        return (dt if dt.tzinfo else dt.replace(tzinfo=JST)).timestamp()
    since_ts, until_ts = _epoch(since), _epoch(until)
    if since_ts is not None and until_ts is not None and since_ts >= until_ts:
        raise HTTPException(400, "since は until より前の日時を指定してください")
    mac = None
    if device_id is not None:
        device = runtime.presence_store.get_device(device_id)
        if device is None:
            raise HTTPException(404, f"デバイス {device_id} は登録されていません")
        mac = device["mac"]
    return mac, since_ts, until_ts

@router.get("/api/v1/presence/events", response_model=list[PresenceEventOut], tags=["presence"])
async def list_presence_events(request: Request, response: Response,
                               limit: int = Query(50, ge=1, le=200),
                               offset: int = Query(0, ge=0, le=1_000_000_000),
                               device_id: int | None = None,
                               since: datetime | None = None,
                               until: datetime | None = None):
    """入退室履歴を新しい順に返す。device_id で端末、since/until (ISO 8601) で期間を絞り込める。

    期間は since 以上・until 未満の半開区間。タイムゾーン未指定の場合は日本時間として扱う。
    limit/offset でページングでき、絞り込み後の総件数を X-Total-Count ヘッダーで返す。
    """
    runtime = request.app.state.runtime
    mac, since_ts, until_ts = _presence_filter(runtime, device_id, since, until)
    id_by_mac = {d["mac"]: d["id"] for d in runtime.presence_store.list_devices()}
    events, total = runtime.presence_store.list_events_page(
        limit=limit, mac=mac, since=since_ts, until=until_ts, offset=offset)
    response.headers["X-Total-Count"] = str(total)
    return [PresenceEventOut(
        id=e["id"], device_id=id_by_mac.get(e["mac"]), mac=e["mac"], name=e["name"],
        kind=e["kind"], at=_iso(e["at"]) or "",
        absence_sec=e["absence_sec"],
        absence_text=(format_absence(e["absence_sec"])
                      if e["kind"] == "returned" and e["absence_sec"] is not None else None))
        for e in events]

@router.get("/api/v1/presence/absence/daily", response_model=list[DailyAbsenceOut], tags=["presence"])
async def daily_absence(request: Request, device_id: int | None = None,
                        since: datetime | None = None,
                        until: datetime | None = None):
    """日別 (日本時間) の外出時間合計を古い順に返す。グラフ表示用。

    日付を跨ぐ外出は日ごとに分割して計上し、時間帯 (intervals) も日ごとに返す。
    絞り込みは履歴APIと同じ
    (device_id / since / until、期間は半開区間、TZ未指定は日本時間)。
    """
    runtime = request.app.state.runtime
    mac, since_ts, until_ts = _presence_filter(runtime, device_id, since, until)
    return [DailyAbsenceOut(**row)
            for row in runtime.presence_store.daily_absence(mac=mac, since=since_ts, until=until_ts)]

@router.post("/api/v1/devices", response_model=DeviceOut, status_code=201, tags=["devices"])
async def create_device(request: Request, body: DeviceCreate):
    runtime = request.app.state.runtime
    mac = normalize_mac(body.mac)
    if mac is None:
        raise HTTPException(400, "MACアドレスの形式が不正です")
    name = body.name.strip()
    if not name:
        raise HTTPException(400, "氏名が空です")
    try:
        device = runtime.presence_store.add_device(mac, name, body.is_owner)
    except ValueError as e:
        raise HTTPException(409, str(e))
    log.info("device registered id=%s mac=%s name=%s owner=%s", device["id"], mac, name, body.is_owner)
    return _device_out(device)

@router.get("/api/v1/devices/{device_id}", response_model=DeviceOut, tags=["devices"])
async def get_device(request: Request, device_id: int):
    device = request.app.state.runtime.presence_store.get_device(device_id)
    if device is None:
        raise HTTPException(404, "デバイスが見つかりません")
    return _device_out(device)

@router.put("/api/v1/devices/{device_id}", response_model=DeviceOut, tags=["devices"])
async def replace_device(request: Request, device_id: int, body: DevicePut):
    """リソースの変更可能な表現を置き換える (PUT)。
    MACアドレスは在席状態のキーでありデバイスの同一性そのものなので変更不可。
    変えたい場合は削除して再登録する。"""
    runtime = request.app.state.runtime
    existing = runtime.presence_store.get_device(device_id)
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
    device = runtime.presence_store.update_device(device_id, name, body.is_owner)
    if device is None:
        raise HTTPException(404, "デバイスが見つかりません")
    log.info("device updated id=%s name=%s owner=%s", device_id, name, body.is_owner)
    return _device_out(device)

@router.delete("/api/v1/devices/{device_id}", status_code=204, tags=["devices"])
async def delete_device(request: Request, device_id: int):
    runtime = request.app.state.runtime
    mac = next((d["mac"] for d in runtime.presence_store.list_devices() if d["id"] == device_id), None)
    if mac is None or not runtime.presence_store.delete_device(device_id):
        raise HTTPException(404, "デバイスが見つかりません")
    runtime.presence_tracker.forget(mac)

