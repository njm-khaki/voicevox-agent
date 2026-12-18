import asyncio
"""ステートマシンの単体テスト (外部サービス不要)。"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.state_machine import (AnnounceJob, InvalidTransitionError, JobEvent,
                               AnnounceQueue, JobMode, JobState)

def test_happy_path_transitions():
    job = AnnounceJob("t1")
    for ev in (JobEvent.BEGIN_GENERATION, JobEvent.BEGIN_SYNTHESIS,
               JobEvent.BEGIN_PLAYBACK, JobEvent.BEGIN_CLEANING, JobEvent.COMPLETE):
        job.transition(ev)
    assert job.state is JobState.COMPLETED and job.is_terminal
    assert [h[0] for h in job.history] == [
        "pending", "generating", "synthesizing", "playing", "cleaning", "completed"]

def test_invalid_transition_raises():
    job = AnnounceJob("t2")
    try:
        job.transition(JobEvent.BEGIN_PLAYBACK)  # pending から再生開始は不可
        assert False, "例外が発生するはず"
    except InvalidTransitionError:
        pass

def test_no_transition_from_terminal():
    job = AnnounceJob("t3")
    job.transition(JobEvent.FAIL)
    try:
        job.transition(JobEvent.BEGIN_GENERATION)
        assert False
    except InvalidTransitionError:
        pass

def test_fail_from_generating():
    job = AnnounceJob("t4")
    job.transition(JobEvent.BEGIN_GENERATION)
    job.transition(JobEvent.FAIL)
    assert job.state is JobState.FAILED

def test_reject_transition():
    job = AnnounceJob("t5")
    job.transition(JobEvent.REJECT)
    assert job.state is JobState.REJECTED and job.is_terminal

def test_queue_unlimited_and_fifo():
    async def go():
        q = AnnounceQueue()
        jobs = [AnnounceJob(f"j{i}") for i in range(5)]
        for j in jobs:
            q.submit(j)
        assert q.active_count == 5 and q.waiting_count == 5   # 件数制限なく積める
        got = [await q.next_job() for _ in range(3)]
        assert got == jobs[:3]                                  # FIFO で取り出される
        got[0].transition(JobEvent.FAIL)                        # 終端にしてから除去する
        q.finish(got[0])
        assert q.active_count == 4                              # 登録簿が唯一の情報源
        snap = q.snapshot()
        assert {x["request_id"] for x in snap} == {"j1", "j2", "j3", "j4"}
    asyncio.run(go())

def test_queue_finish_unknown_is_noop():
    q = AnnounceQueue()
    q.finish(AnnounceJob("ghost"))    # 未登録でも例外にしない
    assert q.active_count == 0

def test_queue_history_keeps_finished_jobs():
    q = AnnounceQueue()
    job = AnnounceJob("hist-1")
    q.submit(job)
    job.transition(JobEvent.BEGIN_GENERATION)
    job.transition(JobEvent.FAIL)   # 終端にしてから finish する
    q.finish(job)
    assert q.active_count == 0
    assert q.get(job.request_id) is job          # 完了後も取得できる
    assert q.recent(10)[0] is job
    assert q.get("unknown-id") is None

def test_queue_history_is_bounded():
    q = AnnounceQueue()
    for i in range(AnnounceQueue.HISTORY_LIMIT + 5):
        job = AnnounceJob(f"hist-bounded-{i}")
        q.submit(job)
        job.transition(JobEvent.FAIL)
        q.finish(job)
    assert len(q.recent(1000)) <= AnnounceQueue.HISTORY_LIMIT + 0  # 処理中0 + 履歴上限

def test_job_duration_freezes_at_terminal():
    job = AnnounceJob("dur-1")
    job.state = JobState.COMPLETED
    job.history = [("pending", 100.0), ("completed", 145.0)]
    assert job.duration_sec() == 45.0            # 完了後は現在時刻に引きずられない

def test_queue_recent_sorted_by_created_at():
    q = AnnounceQueue()
    a = AnnounceJob("ord-a"); a.created_at = 100.0
    b = AnnounceJob("ord-b"); b.created_at = 200.0
    q.submit(a); q.submit(b)
    b.transition(JobEvent.FAIL); q.finish(b)     # b が先に完了しても
    ids = [j.request_id for j in q.recent(10)]
    assert ids == ["ord-b", "ord-a"]             # 作成順 (新しい順) で返る


def test_job_mode_determined_at_creation():
    # 方式は投入時点で一度だけ確定し、表示側で再判定しない
    assert AnnounceJob("m1").mode is JobMode.GENERATE
    assert AnnounceJob("m2", preset_text="テストです", source="web").mode is JobMode.DIRECT
    assert AnnounceJob("m3", preset_text="いってらっしゃい", source="presence").mode is JobMode.PRESET
    assert AnnounceJob("m2", preset_text="テストです", source="web").display_prompt == "テストです"
