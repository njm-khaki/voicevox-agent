"""定期タスクの時刻計算テスト (純粋関数)。"""
import sys
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.scheduler import compute_next_fire, parse_hhmm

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

def test_scheduler_loop_fires_when_time_comes(monkeypatch, main_mod):
    import asyncio as _aio
    from datetime import datetime as _dt
    fired = []
    async def fake_fire():
        fired.append(True)
    now = _dt.now(main_mod._schedule_tz())
    monkeypatch.setattr(main_mod, "fire_scheduled_announce", fake_fire)
    monkeypatch.setattr(main_mod, "SCHEDULE_HOUR", now.hour)
    monkeypatch.setattr(main_mod, "SCHEDULE_MINUTE", now.minute)

    async def run():
        task = _aio.create_task(main_mod.scheduler_loop())
        try:
            for _ in range(100):
                if fired:
                    break
                await _aio.sleep(0.05)
        finally:
            task.cancel()
    _aio.run(run())
    assert fired, "スケジュール時刻になっても発火しなかった"

def test_fire_scheduled_announce_enqueues_with_search(monkeypatch, main_mod):
    import asyncio as _aio
    from types import SimpleNamespace
    submitted = []
    class FakeQueue:
        def submit(self, job):
            submitted.append(job)
            return 0
    async def fake_resolve(name, style):
        return SimpleNamespace(style_id=3, name="ずんだもん", style_name="ノーマル")
    monkeypatch.setattr(main_mod, "resolve_auto_speaker", fake_resolve)
    monkeypatch.setattr(main_mod, "queue", FakeQueue())
    _aio.run(main_mod.fire_scheduled_announce())
    assert len(submitted) == 1
    job = submitted[0]
    assert job.req.use_search is True          # ニュースのため検索は常にON
    assert job.req.speaker_id == 3
    assert job.preset_text is None             # 文章はGeminiに生成させる

def test_fire_scheduled_announce_gives_up_after_retries(monkeypatch, main_mod):
    import asyncio as _aio
    calls = {"n": 0}
    async def always_fail(name, style):
        calls["n"] += 1
        raise RuntimeError("voicevox down")
    async def no_sleep(sec):
        pass
    submitted = []
    class FakeQueue:
        def submit(self, job):
            submitted.append(job)
            return 0
    monkeypatch.setattr(main_mod, "resolve_auto_speaker", always_fail)
    monkeypatch.setattr(main_mod, "queue", FakeQueue())
    monkeypatch.setattr(_aio, "sleep", no_sleep)
    _aio.run(main_mod.fire_scheduled_announce())   # 例外で落ちないこと
    assert calls["n"] == 3 and submitted == []
