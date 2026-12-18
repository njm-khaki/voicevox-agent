"""アナウンスジョブの直列処理ワーカー (生成 -> 合成 -> 再生 -> 後始末)。"""
from __future__ import annotations
import asyncio
import logging
from pathlib import Path

from app.services.errors import AnnounceError

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.runtime import Runtime
from app.services.generation import GenerationService
from app.services.playback import PlaybackService
from app.services.synthesis import SynthesisService
from app.state_machine import AnnounceJob, InvalidTransitionError, JobEvent, JobState

log = logging.getLogger("voicevox_agent")

class AnnounceWorker:
    def __init__(self, runtime: Runtime):
        self.runtime = runtime
        self.generation = GenerationService(runtime)
        self.synthesis = SynthesisService(runtime)
        self.playback = PlaybackService(runtime)

    async def process_job(self, job: AnnounceJob) -> None:
        """キューから取り出したジョブを1件処理する (生成 -> 合成 -> 再生 -> 後始末)。
        ワーカーが直列に呼ぶため、音声が重なることはない。例外はすべてジョブに記録し、
        ワーカー自体は落とさない (後続のジョブを止めないため)。"""
        req = job.req
        speaker = job.speaker
        wav: Path | None = None
        try:
            async with asyncio.timeout(self.runtime.settings.job_timeout_sec):  # 期限は処理時間のみ (キュー待ちは含めない)
                if req is None or speaker is None:
                    raise AnnounceError(500, "ジョブの内容が不正です (req/speaker 未設定)")
                job.transition(JobEvent.BEGIN_GENERATION)
                job.generated_text = job.preset_text if job.preset_text else await self.generation.generate_text(req, speaker)
                job.transition(JobEvent.BEGIN_SYNTHESIS)
                wav = await self.synthesis.synthesize(job.generated_text, speaker.style_id, req.speed_scale)  # 合成は解決済みの話者を正とする (req.speaker_id は未指定があり得る)
                job.transition(JobEvent.BEGIN_PLAYBACK)
                await self.playback.play(wav)
                job.playback_succeeded = True
        except AnnounceError as e:
            job.error_status, job.error_detail = e.status, e.detail
        except TimeoutError:
            job.error_status, job.error_detail = 504, f"処理がタイムアウトしました ({self.runtime.settings.job_timeout_sec}秒)"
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
                self.runtime.queue.finish(job)
                job.done.set()

    async def run(self) -> None:
        """実行キューを FIFO で1件ずつ処理し続けるバックグラウンドワーカー。"""
        while True:
            job = await self.runtime.queue.next_job()
            try:
                await self.process_job(job)
            finally:
                self.runtime.queue.task_done()
