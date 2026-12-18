"""VOICEVOX Engine による音声合成 (長文の分割合成と WAV 連結を含む)。"""
from __future__ import annotations
import logging
import re
import uuid
import wave
from pathlib import Path

from app.services.errors import AnnounceError

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.runtime import Runtime

log = logging.getLogger("voicevox_agent")

def split_text_for_synthesis(text: str, max_chars: int) -> list[str]:
    """長文を文境界で max_chars 以下の断片に分ける。

    VOICEVOX は長文を1回で合成すると失敗やタイムアウトの恐れがあるため、
    句点で区切って少しずつ合成する (実践的にも推奨される方式)。
    文が単体で長い場合は読点で、それでも長い場合は文字数で強制分割する。
    連結すると元の文章に戻る (文字は失われない)。
    """
    if max_chars < 1:
        raise ValueError(f"max_chars は1以上でなければなりません: {max_chars}")  # 0以下だと強制分割が無限ループになるため明示的に弾く
    pieces: list[str] = []
    for sentence in [x for x in re.split(r"(?<=[。！？!?])", text) if x]:
        if len(sentence) <= max_chars:
            pieces.append(sentence)
        else:
            pieces.extend(y for y in re.split(r"(?<=[、,])", sentence) if y)
    chunks: list[str] = []
    cur = ""
    for piece in pieces:
        while len(piece) > max_chars:
            if cur:
                chunks.append(cur); cur = ""
            chunks.append(piece[:max_chars]); piece = piece[max_chars:]
        if cur and len(cur) + len(piece) > max_chars:
            chunks.append(cur); cur = ""
        cur += piece
    if cur:
        chunks.append(cur)
    return chunks or ([text] if text else [])

def _merge_wavs(parts: list[Path], out: Path, gap_sec: float = 0.2) -> None:
    """断片 WAV を、断片間に短い無音を挟んで1つの WAV に連結する (形式は先頭の断片に合わせる)。"""
    with wave.open(str(parts[0]), "rb") as w:
        params = w.getparams()
    gap = b"\x00" * int(params.framerate * gap_sec * params.nchannels * params.sampwidth)
    with wave.open(str(out), "wb") as wo:
        wo.setparams(params)
        for i, cp in enumerate(parts):
            if i:
                wo.writeframes(gap)
            with wave.open(str(cp), "rb") as wi:
                wo.writeframes(wi.readframes(wi.getnframes()))

class SynthesisService:
    def __init__(self, runtime: Runtime):
        self.runtime = runtime

    async def _synth_one(self, text: str, speaker_id: int, speed: float) -> bytes:
        """1断片分の audio_query -> synthesis を行い WAV バイト列を返す。"""
        h = self.runtime.http
        try:
            q = await h.post(f"{self.runtime.settings.voicevox_url}/audio_query", params={"text": text, "speaker": speaker_id})
            if q.status_code == 400 or q.status_code == 422:
                raise AnnounceError(400, f"speaker_id={speaker_id} は存在しないか、文章が不正です")
            q.raise_for_status()
            query = q.json(); query["speedScale"] = speed
            s = await h.post(f"{self.runtime.settings.voicevox_url}/synthesis", params={"speaker": speaker_id}, json=query)
            s.raise_for_status()
        except AnnounceError:
            raise
        except Exception as e:
            raise AnnounceError(502, f"VOICEVOX Engine での合成に失敗しました: {e}")
        return s.content

    async def synthesize(self, text: str, speaker_id: int, speed: float) -> Path:
        """文章を文境界で分割して順に合成し、1つの WAV に連結して返す。

        長文を1回で合成すると VOICEVOX 側の失敗・タイムアウトの恐れがあるための対策。
        短文 (1断片) の場合は従来どおり1回の合成で返す。
        """
        if not text.strip():
            raise AnnounceError(502, "合成する文章が空です")
        chunks = split_text_for_synthesis(text, self.runtime.settings.synthesis_chunk_chars)
        if len(chunks) > 1:
            log.info("synthesis split into %d chunks (chars=%s)", len(chunks), [len(c) for c in chunks])
        parts: list[Path] = []
        result: Path | None = None
        try:
            for c in chunks:
                data = await self._synth_one(c, speaker_id, speed)
                cp = self.runtime.settings.audio_tmp_dir / f"{uuid.uuid4()}.part.wav"
                cp.write_bytes(data)
                parts.append(cp)
            if len(parts) == 1:
                result = parts[0]
            else:
                result = self.runtime.settings.audio_tmp_dir / f"{uuid.uuid4()}.wav"
                _merge_wavs(parts, result)
            return result
        except BaseException:
            if result is not None:
                result.unlink(missing_ok=True)   # 連結失敗時に書きかけの結果ファイルを残さない
            raise
        finally:
            for cp in parts:
                if cp != result:
                    cp.unlink(missing_ok=True)

