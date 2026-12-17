"""実行時依存 (設定・HTTPクライアント・キュー・永続化) の束。

lifespan で1つ生成し、サービスとルートへ明示的に渡す。
モジュールグローバルに状態を散らさないための受け皿で、
テストでは必要な依存だけ差し替えた Runtime を組み立てられる。
"""
from dataclasses import dataclass

import httpx

from app.config import Settings
from app.services.presence import PresenceStore, PresenceTracker
from app.state_machine import AnnounceQueue

@dataclass
class Runtime:
    settings: Settings
    http: httpx.AsyncClient
    queue: AnnounceQueue
    presence_store: PresenceStore
    presence_tracker: PresenceTracker
