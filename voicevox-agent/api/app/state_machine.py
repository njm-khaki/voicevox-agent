"""読み上げジョブのステートマシン。

旧実装は `_inflight` カウンタ + `asyncio.Lock` + ローカル変数で状態を管理しており、
「いまこのリクエストがどの段階にあるか」がデータとして存在しなかった。
そのため (1) 異常系でカウンタがずれても検出できない (2) 待機中と再生中の区別ができない
(3) 処理が固まった場合に保持され続ける、といった問題があった。

ここではジョブのライフサイクルを明示的な状態遷移として定義する。
- 許可されていない遷移は InvalidTransitionError で即座に失敗させる (バグを早期検出する)
- リクエストは無制限の実行キュー (FIFO) に積み、ワーカーが1件ずつ順に処理する
  (件数制限は設けない。キューの中身は「ジョブ登録簿」を唯一の情報源とする)
- 遷移履歴をジョブに保持し、ログ/ヘルスチェックから状態を観測できるようにする

遷移図:
    PENDING --BEGIN_GENERATION--> GENERATING --BEGIN_SYNTHESIS--> SYNTHESIZING
    SYNTHESIZING --BEGIN_PLAYBACK--> PLAYING --BEGIN_CLEANING--> CLEANING
    CLEANING --COMPLETE--> COMPLETED (終端)
    任意の実行中状態 --FAIL--> FAILED (終端) / CLEANING --FAIL--> FAILED
    PENDING --REJECT--> REJECTED (終端: 現在のキュー方式では未使用。将来の受付拒否用に定義のみ残す)
"""
from __future__ import annotations

import asyncio, logging, time
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    # 実行時の循環インポートを避けるため型チェック時のみ参照する
    from app.schemas import AnnounceRequest, Speaker

log = logging.getLogger("voicevox_agent.fsm")

class JobState(Enum):
    PENDING = "pending"
    GENERATING = "generating"
    SYNTHESIZING = "synthesizing"
    PLAYING = "playing"
    CLEANING = "cleaning"
    COMPLETED = "completed"
    FAILED = "failed"
    REJECTED = "rejected"

TERMINAL_STATES = {JobState.COMPLETED, JobState.FAILED, JobState.REJECTED}

class JobEvent(Enum):
    BEGIN_GENERATION = "begin_generation"
    BEGIN_SYNTHESIS = "begin_synthesis"
    BEGIN_PLAYBACK = "begin_playback"
    BEGIN_CLEANING = "begin_cleaning"
    COMPLETE = "complete"
    FAIL = "fail"
    REJECT = "reject"

TRANSITIONS: dict[tuple[JobState, JobEvent], JobState] = {
    (JobState.PENDING, JobEvent.BEGIN_GENERATION): JobState.GENERATING,
    (JobState.PENDING, JobEvent.REJECT): JobState.REJECTED,
    (JobState.PENDING, JobEvent.FAIL): JobState.FAILED,
    (JobState.GENERATING, JobEvent.BEGIN_SYNTHESIS): JobState.SYNTHESIZING,
    (JobState.GENERATING, JobEvent.FAIL): JobState.FAILED,
    (JobState.SYNTHESIZING, JobEvent.BEGIN_PLAYBACK): JobState.PLAYING,
    (JobState.SYNTHESIZING, JobEvent.FAIL): JobState.FAILED,
    (JobState.PLAYING, JobEvent.BEGIN_CLEANING): JobState.CLEANING,
    (JobState.PLAYING, JobEvent.FAIL): JobState.FAILED,  # ファイル未生成など再生前段の失敗用
    (JobState.CLEANING, JobEvent.COMPLETE): JobState.COMPLETED,
    (JobState.CLEANING, JobEvent.FAIL): JobState.FAILED,
}

class InvalidTransitionError(RuntimeError):
    pass

class JobMode(Enum):
    """ジョブの投入時点で確定する読み上げ方式。

    方式の判定は投入境界で一度だけ行い、以降（表現・ログ・処理）は
    再判定せずこの値を使う。判定材料は投入元と preset_text / req.text。
    """
    GENERATE = "generate"  # Geminiで文章を生成して読み上げる
    DIRECT = "direct"      # 指定された文章をそのまま読み上げる
    PRESET = "preset"      # 定型文（入退室アナウンス）を読み上げる

@dataclass
class AnnounceJob:
    request_id: str
    state: JobState = JobState.PENDING
    history: list[tuple[str, float]] = field(default_factory=list)
    playback_succeeded: bool = False
    source: str = "web"  # web / schedule / presence (投入元)
    created_at: float = field(default_factory=time.time)
    # キューで運ぶためのペイロード (生成に使うリクエストと話者)
    req: AnnounceRequest | None = None
    speaker: Speaker | None = None
    speaker_name: str = ""
    generated_text: str = ""
    preset_text: str | None = None  # 指定時は文章生成をスキップし、この文をそのまま読み上げる (入退室アナウンス等)
    error_status: int | None = None
    error_detail: str = ""
    done: asyncio.Event = field(default_factory=asyncio.Event)
    mode: JobMode = field(init=False)

    def __post_init__(self) -> None:
        # 方式はここで一度だけ確定させる。表示側で source や req.text から
        # 再判定しない（判定が複数箇所に散ると、変更時に漏れるため）
        if self.source == "presence":
            self.mode = JobMode.PRESET
        elif self.preset_text:
            self.mode = JobMode.DIRECT
        else:
            self.mode = JobMode.GENERATE
        self.history.append((self.state.value, time.monotonic()))

    @property
    def display_prompt(self) -> str:
        """表現上の prompt。定型文・直接読み上げでは読み上げ文そのもの。"""
        if self.preset_text:
            return self.preset_text
        return (self.req.prompt or "") if self.req else ""

    @property
    def is_terminal(self) -> bool:
        return self.state in TERMINAL_STATES

    def transition(self, event: JobEvent) -> JobState:
        key = (self.state, event)
        if key not in TRANSITIONS:
            raise InvalidTransitionError(
                f"job {self.request_id}: {self.state.value} に対する {event.value} は許可されていません")
        self.state = TRANSITIONS[key]
        self.history.append((self.state.value, time.monotonic()))
        log.info("job %s -> %s", self.request_id, self.state.value)
        return self.state

    def elapsed_sec(self) -> float:
        return time.monotonic() - self.history[0][1]

    def duration_sec(self) -> float:
        """作成からの経過時間。終端状態では完了時点の所要時間で固定される。"""
        if self.is_terminal:
            return self.history[-1][1] - self.history[0][1]
        return self.elapsed_sec()

class AnnounceQueue:
    """読み上げリクエストの実行キュー (FIFO・無制限)。

    受け付けたジョブはすべてキューに積み、ワーカーが1件ずつ取り出して処理する。
    登録簿 (dict) が「キュー待ち + 処理中」の唯一の情報源であり、個別カウンタは持たない。
    音声ファイルは処理時に初めて生成されるため、キューに積まれるのは小さなジョブ情報のみ。
    """

    HISTORY_LIMIT = 100  # 完了済みジョブを保持する上限 (状態取得のために残す)

    def __init__(self) -> None:
        self._queue: asyncio.Queue[str] = asyncio.Queue()  # maxsize=0 = 無制限
        self._jobs: dict[str, AnnounceJob] = {}
        self._history: dict[str, AnnounceJob] = {}

    @property
    def active_count(self) -> int:
        """キュー待ち + 処理中の合計件数。"""
        return len(self._jobs)

    @property
    def waiting_count(self) -> int:
        """まだ処理が始まっていない件数。"""
        return self._queue.qsize()

    def submit(self, job: AnnounceJob) -> int:
        """ジョブをキューの末尾に積む。戻り値は積んだ時点の待ち件数 (自分の前にいる件数)。"""
        ahead = self._queue.qsize() + (1 if any(j.state != JobState.PENDING for j in self._jobs.values()) else 0)
        self._jobs[job.request_id] = job
        self._queue.put_nowait(job.request_id)
        return ahead

    async def next_job(self) -> AnnounceJob:
        request_id = await self._queue.get()
        return self._jobs[request_id]

    def task_done(self) -> None:
        self._queue.task_done()

    def finish(self, job: AnnounceJob) -> None:
        if not job.is_terminal:
            # 通常経路では起こらない。状態遷移の組み立てミスを検出するため警告する
            log.warning("job %s が非終端状態 (%s) のままキューから除去されました", job.request_id, job.state.value)
        if self._jobs.pop(job.request_id, None) is not None:
            # 完了後も状態を取得できるよう履歴に残す (上限を超えたら古い順に捨てる)
            self._history[job.request_id] = job
            while len(self._history) > self.HISTORY_LIMIT:
                self._history.pop(next(iter(self._history)))

    def get(self, request_id: str) -> AnnounceJob | None:
        """処理中・完了済みを問わずジョブを引く。無ければ None。"""
        return self._jobs.get(request_id) or self._history.get(request_id)

    def recent(self, limit: int = 20) -> list[AnnounceJob]:
        """新しい順に最大 limit 件 (処理中 + 完了済み)。"""
        all_jobs = list(self._history.values()) + list(self._jobs.values())
        all_jobs.sort(key=lambda j: j.created_at, reverse=True)
        return all_jobs[:limit]

    def snapshot(self) -> list[dict]:
        return [{"request_id": j.request_id, "state": j.state.value, "elapsed_sec": round(j.elapsed_sec(), 1)}
                for j in self._jobs.values()]
