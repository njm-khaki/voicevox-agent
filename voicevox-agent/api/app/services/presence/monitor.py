"""入退室監視ループ: 定期スキャン、在席判定、アナウンス発火。

誤判定対策: 退出は「不在がエージング時間 (既定180秒) 継続したら」と時間で
判断し、復帰は連続検出 (既定2回) で確定してフラッピングを防ぐ。
"""
from __future__ import annotations
import asyncio
import logging, time, uuid
from typing import TYPE_CHECKING

from app.prompts import presence_text
from app.schemas import AnnounceRequest
from app.services.presence.scan import scan_present_macs
from app.services.speakers import SpeakerService
from app.state_machine import AnnounceJob

if TYPE_CHECKING:
    from app.runtime import Runtime

log = logging.getLogger("voicevox_agent.presence")

class PresenceMonitor:
    """定期的に LAN をスキャンし、登録デバイスの入退室を検出してアナウンスする。"""

    def __init__(self, runtime: Runtime):
        self.runtime = runtime
        self.speakers = SpeakerService(runtime)

    async def announce_presence(self, name: str, kind: str, absence_sec: float | None) -> None:
        """入退室アナウンスを実行キューに投入する (文面は定型文)。
        話者は PRESENCE_SPEAKER_NAME が未指定なら毎回ランダムに選ぶ。
        VOICEVOX が一時的に応答しない場合は 60 秒間隔で最大3回再試行する。
        監視ループを止めないよう、呼び出し側でバックグラウンドタスクとして実行する。"""
        speaker = None
        for attempt in range(3):
            try:
                speaker = await self.speakers.resolve_auto_speaker(self.runtime.settings.presence_speaker_name, self.runtime.settings.presence_speaker_style)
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
        self.runtime.queue.submit(job)
        log.info("presence announce queued: %s", text)

    async def run(self) -> None:
        """定期的に LAN をスキャンし、登録デバイスの入退室を検出してアナウンスする。"""
        while True:
            try:
                devices = self.runtime.presence_store.list_devices()
                if devices:
                    present_macs = await asyncio.to_thread(
                        scan_present_macs, self.runtime.settings.presence_subnet or None)
                    now = time.time()
                    for d in devices:
                        mac = d["mac"]
                        if not self.runtime.presence_tracker.is_known(mac):
                            saved = self.runtime.presence_store.get_state(mac)
                            if saved is not None:
                                self.runtime.presence_tracker.seed(mac, bool(saved["present"]), saved["left_at"])
                        seen = mac in present_macs
                        was_known = self.runtime.presence_tracker.is_known(mac)
                        event = self.runtime.presence_tracker.observe(mac, seen, now)
                        if not was_known:
                            cur = self.runtime.presence_tracker.current(mac)
                            if cur is not None:
                                self.runtime.presence_store.set_state(mac, cur[0], cur[1], now if seen else d["last_seen"])
                        if seen:
                            self.runtime.presence_store.set_state(mac, True, None, now)
                        if event is None:
                            continue
                        kind, left_at = event
                        if kind == "left":
                            left_at = left_at if left_at is not None else now  # left では常に時刻を持つ (型上の防御)
                            self.runtime.presence_store.set_state(mac, False, left_at, d["last_seen"])
                            self.runtime.presence_store.record_event(mac, d["name"], "left", left_at, None)
                            asyncio.create_task(self.announce_presence(d["name"], "left", None))
                        else:
                            absence = (now - left_at) if left_at else None
                            self.runtime.presence_store.record_event(mac, d["name"], "returned", now, absence)
                            asyncio.create_task(self.announce_presence(d["name"], "returned", absence))
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("presence monitor scan failed (次の周期で再試行します)")
            await asyncio.sleep(self.runtime.settings.presence_scan_interval_sec)
