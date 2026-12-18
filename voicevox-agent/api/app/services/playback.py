"""サーバー接続スピーカーでの音声再生。"""
from __future__ import annotations
import asyncio
from pathlib import Path

from app.services.errors import AnnounceError

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.runtime import Runtime

class PlaybackService:
    def __init__(self, runtime: Runtime):
        self.runtime = runtime

    async def play(self, path: Path) -> None:
        """再生のみを行う。ファイル削除は呼び出し側が CLEANING 状態で責任を持つ。
        キャンセル (ジョブタイムアウト等) された場合は再生プロセスを確実に終了させる。"""
        try:
            proc = await asyncio.create_subprocess_exec(self.runtime.settings.playback_command, str(path),
                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        except OSError:
            raise AnnounceError(502, f"再生コマンド {self.runtime.settings.playback_command} が実行できません (コンテナ内に存在しないか、パスが不正です)")
        try:
            _, err = await proc.communicate()
        except asyncio.CancelledError:
            proc.kill()
            raise
        if proc.returncode != 0:
            raise AnnounceError(502, f"再生に失敗しました ({self.runtime.settings.playback_command}): {err.decode()[:200]}")
