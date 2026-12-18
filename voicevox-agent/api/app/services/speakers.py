"""VOICEVOX Engine の話者一覧取得と話者解決。"""
from __future__ import annotations
import logging
import random

from app.services.errors import AnnounceError

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.runtime import Runtime
from app.schemas import Speaker

log = logging.getLogger("voicevox_agent")

def pick_random_speaker(speakers: list[Speaker], rng: random.Random | None = None) -> Speaker:
    """キャラクターごとに代表スタイル (ノーマル優先、なければ先頭) を候補とし、1つをランダムに選ぶ。"""
    by_name: dict[str, list[Speaker]] = {}
    for sp in speakers:
        by_name.setdefault(sp.name, []).append(sp)
    candidates = [next((x for x in styles if x.style_name == "ノーマル"), styles[0])
                  for styles in by_name.values()]
    return (rng or random).choice(candidates)

class SpeakerService:
    def __init__(self, runtime: Runtime):
        self.runtime = runtime

    async def fetch_speakers(self) -> list[Speaker]:
        try:
            r = await self.runtime.http.get(f"{self.runtime.settings.voicevox_url}/speakers"); r.raise_for_status()
        except Exception as e:
            raise AnnounceError(502, f"VOICEVOX Engine に接続できません: {e}")
        return [Speaker(name=s["name"], speaker_uuid=s["speaker_uuid"], style_id=st["id"], style_name=st["name"])
                for s in r.json() for st in s["styles"]]

    async def resolve_speaker(self, speaker_id: int) -> Speaker:
        """style id から話者情報を解決する。不正な id は生成APIを呼ぶ前に 400 で弾く。"""
        for sp in await self.fetch_speakers():
            if sp.style_id == speaker_id:
                return sp
        raise AnnounceError(400, f"speaker_id={speaker_id} は存在しません")

    async def resolve_speaker_by_name(self, name: str, style_name: str) -> Speaker:
        """話者名+スタイル名から解決する。スタイルが見つからなければその話者の先頭スタイルを使う。"""
        speakers = await self.fetch_speakers()
        for sp in speakers:
            if sp.name == name and sp.style_name == style_name:
                return sp
        for sp in speakers:
            if sp.name == name:
                return sp
        raise AnnounceError(400, f"話者「{name}」が見つかりません")

    async def resolve_random_speaker(self) -> Speaker:
        speakers = await self.fetch_speakers()
        if not speakers:
            raise AnnounceError(502, "VOICEVOX に接続できません")
        return pick_random_speaker(speakers)

    async def resolve_auto_speaker(self, pinned_name: str, pinned_style: str) -> Speaker:
        """話者が固定指定されていればその話者、未指定 (空) ならランダムに選ぶ。"""
        if pinned_name:
            return await self.resolve_speaker_by_name(pinned_name, pinned_style)
        return await self.resolve_random_speaker()

