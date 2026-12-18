"""定期タスクの時刻計算テスト (純粋関数)。"""
import sys
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.config import Settings
from app.services.scheduler import SchedulerService, compute_next_fire, owner_gate_allows, parse_hhmm
from app.services.presence import OwnerStatus
from app.services.speakers import SpeakerService

TZ = ZoneInfo("Asia/Tokyo")
def at(day: int, h: int, m: int) -> datetime:
    return datetime(2026, 12, day, h, m, tzinfo=TZ)

def test_parse_hhmm():
    assert parse_hhmm("07:00") == (7, 0)
    assert parse_hhmm("7:05") == (7, 5)
    with pytest.raises(ValueError): parse_hhmm("7時")
    with pytest.raises(ValueError): parse_hhmm("25:00")

def test_next_fire_before_time_is_today():
    assert compute_next_fire(at(8, 6, 0), 7, 0, 10, None) == at(8, 7, 0)

def test_next_fire_exactly_at_time_fires_immediately():
    assert compute_next_fire(at(8, 7, 0), 7, 0, 10, None) == at(8, 7, 0)

def test_next_fire_within_grace_fires_today():
    # 7:05 に起動した場合 (グレース10分内) は当日分として即時実行する
    assert compute_next_fire(at(8, 7, 5), 7, 0, 10, None) == at(8, 7, 0)

def test_next_fire_beyond_grace_is_tomorrow():
    assert compute_next_fire(at(8, 8, 0), 7, 0, 10, None) == at(9, 7, 0)

def test_next_fire_already_fired_today_is_tomorrow():
    assert compute_next_fire(at(8, 6, 0), 7, 0, 10, date(2026, 12, 8)) == at(9, 7, 0)

# ---------- スケジューラループ / 発火処理の統合テスト ----------

def test_scheduler_loop_fires_when_time_comes(monkeypatch, make_runtime):
    import asyncio as _aio
    from datetime import datetime as _dt
    fired = []
    async def fake_fire():
        fired.append(True)
    service = SchedulerService(make_runtime())
    now = _dt.now(service.schedule_tz())
    service.fire_scheduled_announce = fake_fire
    service.runtime.settings.schedule_hour = now.hour
    service.runtime.settings.schedule_minute = now.minute

    async def run():
        task = _aio.create_task(service.run())
        try:
            for _ in range(100):
                if fired:
                    break
                await _aio.sleep(0.05)
        finally:
            task.cancel()
    _aio.run(run())
    assert fired, "スケジュール時刻になっても発火しなかった"

def test_fire_scheduled_announce_enqueues_with_search(monkeypatch, make_runtime):
    import asyncio as _aio
    from types import SimpleNamespace
    submitted = []
    class FakeQueue:
        def submit(self, job):
            submitted.append(job)
            return 0
    async def fake_resolve(self, name, style):
        return SimpleNamespace(style_id=3, name="ずんだもん", style_name="ノーマル")
    monkeypatch.setattr(SpeakerService, "resolve_auto_speaker", fake_resolve)
    service = SchedulerService(make_runtime(queue=FakeQueue()))
    _aio.run(service.fire_scheduled_announce())
    assert len(submitted) == 1
    job = submitted[0]
    assert job.req.use_search is True          # ニュースのため検索は常にON
    assert job.req.speaker_id == 3
    assert job.preset_text is None             # 文章はGeminiに生成させる

def test_fire_scheduled_announce_gives_up_after_retries(monkeypatch, make_runtime):
    import asyncio as _aio
    calls = {"n": 0}
    async def always_fail(self, name, style):
        calls["n"] += 1
        raise RuntimeError("voicevox down")
    async def no_sleep(sec):
        pass
    submitted = []
    class FakeQueue:
        def submit(self, job):
            submitted.append(job)
            return 0
    monkeypatch.setattr(SpeakerService, "resolve_auto_speaker", always_fail)
    monkeypatch.setattr(_aio, "sleep", no_sleep)
    service = SchedulerService(make_runtime(queue=FakeQueue()))
    _aio.run(service.fire_scheduled_announce())   # 例外で落ちないこと
    assert calls["n"] == 3 and submitted == []

def test_owner_gate_allows():
    assert owner_gate_allows(owners=0, home=0, unknown=0) is True    # オーナー未登録は常時実行
    assert owner_gate_allows(owners=2, home=1, unknown=0) is True    # 1台でも在室なら実行
    assert owner_gate_allows(owners=2, home=0, unknown=1) is True    # 未確認があれば実行 (鳴らなさすぎ防止)
    assert owner_gate_allows(owners=1, home=0, unknown=0) is False   # 全員外出確定なら実行しない
    assert owner_gate_allows(owners=3, home=0, unknown=0) is False

def test_fire_scheduled_announce_owner_gate(monkeypatch, make_runtime):
    import asyncio as _aio
    from types import SimpleNamespace
    submitted = []
    class FakeQueue:
        def submit(self, job):
            submitted.append(job)
            return 0
    async def fake_resolve(self, name, style):
        return SimpleNamespace(style_id=3, name="ずんだもん", style_name="ノーマル")
    monkeypatch.setattr(SpeakerService, "resolve_auto_speaker", fake_resolve)
    service = SchedulerService(make_runtime(
        settings=Settings(presence_enabled=True), queue=FakeQueue()))

    def set_owner_status(status):
        monkeypatch.setattr(service.runtime.presence_store, "owner_status", lambda: status)

    # 全オーナー端末が外出中 → 実行しない
    set_owner_status(OwnerStatus(owners=2, home=0, unknown=0))
    _aio.run(service.fire_scheduled_announce())
    assert submitted == []
    # 1台でも在室 → 実行する
    set_owner_status(OwnerStatus(owners=2, home=1, unknown=0))
    _aio.run(service.fire_scheduled_announce())
    assert len(submitted) == 1
    # 状態未確認のオーナー端末がある → 実行する (鳴らなさすぎ防止)
    set_owner_status(OwnerStatus(owners=1, home=0, unknown=1))
    _aio.run(service.fire_scheduled_announce())
    assert len(submitted) == 2
    # 入退室監視が無効なら在席状態は古い可能性があるためゲートしない
    service.runtime.settings.presence_enabled = False
    set_owner_status({"owners": 1, "home": 0, "unknown": 0})
    _aio.run(service.fire_scheduled_announce())
    assert len(submitted) == 3
