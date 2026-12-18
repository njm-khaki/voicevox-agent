"""定期実行: 次回発火時刻の計算 (純粋関数) と、目覚ましアナウンスの発火ループ。

「毎日 HH:MM に実行する」ための次回実行時刻の算出は純粋関数として切り出し、テスト可能にする。
実際の発火 (キューへの投入) は SchedulerService が担う。

- 予定時刻前なら当日の予定時刻
- 予定時刻を過ぎていてもグレース時間内なら当日分として即時実行する
  (コンテナ再起動が 7:00 直後だった場合に、その日の目覚ましを落とさないため)
- 既に当日分を実行済みなら翌日
"""
from __future__ import annotations
import asyncio
import logging
import uuid
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.config import parse_hhmm  # noqa: F401  (設定読み込みと共通のため config に置き、ここで再公開)
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.runtime import Runtime
from app.schemas import AnnounceRequest, Speaker
from app.services.presence.store import OwnerStatus
from app.services.speakers import SpeakerService
from app.state_machine import AnnounceJob

log = logging.getLogger("voicevox_agent")

def compute_next_fire(now: datetime, hour: int, minute: int,
                      grace_minutes: int, last_fired: date | None) -> datetime:
    """次に発火すべき日時を返す (now と同じタイムゾーンの aware datetime)。"""
    today_fire = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if last_fired == today_fire.date():
        return today_fire + timedelta(days=1)
    if now < today_fire:
        return today_fire
    if now - today_fire <= timedelta(minutes=grace_minutes):
        return today_fire  # 過ぎているがグレース内: ループ側で即時発火する
    return today_fire + timedelta(days=1)

def owner_gate_allows(owners: int, home: int, unknown: int) -> bool:
    """オーナー在席状況から目覚ましを実行してよいかを判定する。

    - オーナー端末が未登録なら常時実行 (機能はオプトイン。既存利用者の目覚ましを止めない)
    - 1台でも在室中なら実行
    - 状態未確認のオーナー端末がある場合も実行する (不確実な情報で目覚ましを落とさない。
      鳴りすぎより鳴らない方が実害が大きいため)
    - 全オーナー端末が外出確定の場合のみ実行しない
    """
    return owners == 0 or home > 0 or unknown > 0


class SchedulerService:
    def __init__(self, runtime: Runtime):
        self.runtime = runtime
        self.speakers = SpeakerService(runtime)

    def gate_decision(self) -> tuple[bool, "OwnerStatus"]:
        """目覚ましを実行してよいかの判定を一箇所で完結させる。

        発火時と確認用ステータスの両方がこの判定だけを使い、条件を
        それぞれで再評価しない。戻り値は (実行してよいか, オーナー在席集計)。
        """
        status = self.runtime.presence_store.owner_status()
        will_run = (not self.runtime.settings.presence_enabled
                    or owner_gate_allows(status.owners, status.home, status.unknown))
        return will_run, status

    def owner_gate_status(self) -> dict:
        """目覚ましのオーナーゲート状態 (確認用)。will_run は現時点で発火したら実行されるか。"""
        will_run, status = self.gate_decision()
        return {"owners": status.owners, "home": status.home, "unknown": status.unknown,
                "presence_enabled": self.runtime.settings.presence_enabled, "will_run": will_run}

    def schedule_tz(self):
        try:
            return ZoneInfo(self.runtime.settings.schedule_timezone)
        except ZoneInfoNotFoundError:
            log.warning("timezone %s が見つからないため UTC+9 で代替します", self.runtime.settings.schedule_timezone)
            return timezone(timedelta(hours=9), name="JST")

    async def fire_scheduled_announce(self) -> None:
        """定期タスクの発火: 目覚まし+ニュースのジョブをキューに積む (応答は待たない)。
        話者は SCHEDULE_SPEAKER_NAME が未指定なら毎回ランダムに選ぶ。
        VOICEVOX が一時的に応答しない場合は 5 分間隔で最大3回まで再試行する。
        オーナー端末が登録されていて全て外出中の場合は実行しない (不在時OFF)。"""
        will_run, status = self.gate_decision()
        if not will_run:
            log.info("schedule: オーナー端末が全て外出中のため目覚ましを実行しません (owners=%d)",
                     status.owners)
            return
        speaker = None
        for attempt in range(3):
            try:
                speaker = await self.speakers.resolve_auto_speaker(self.runtime.settings.schedule_speaker_name, self.runtime.settings.schedule_speaker_style)
                break
            except Exception as e:
                log.warning("schedule: speaker resolve failed (%s) attempt=%d", e, attempt + 1)
                if attempt < 2:
                    await asyncio.sleep(300)
        if speaker is None:
            log.error("schedule: 話者を解決できなかったため本日分をスキップします")
            return
        req = AnnounceRequest(prompt=self.runtime.settings.schedule_prompt, speaker_id=speaker.style_id,
                              speed_scale=1.0, use_search=True)  # ニュースのため検索は常にON
        job = AnnounceJob(request_id=str(uuid.uuid4()), req=req, speaker=speaker,
                          speaker_name=speaker.name, source="schedule")
        ahead = self.runtime.queue.submit(job)
        log.info("schedule: morning announce queued id=%s speaker=%s ahead=%d", job.request_id, speaker.name, ahead)

    async def run(self) -> None:
        """毎日 SCHEDULE_TIME (SCHEDULE_TIMEZONE) に fire_scheduled_announce を呼ぶループ。
        60秒刻みで再計算するため、時刻変更やサスペンド復帰にも追随する。"""
        tz = self.schedule_tz()
        last_fired = None
        while True:
            now = datetime.now(tz)
            target = compute_next_fire(now, self.runtime.settings.schedule_hour, self.runtime.settings.schedule_minute, self.runtime.settings.schedule_grace_minutes, last_fired)
            wait = (target - now).total_seconds()
            if wait > 0:
                await asyncio.sleep(min(wait, 60))
                continue
            last_fired = target.date()
            log.info("schedule: firing morning announce for %s", last_fired)
            await self.fire_scheduled_announce()

