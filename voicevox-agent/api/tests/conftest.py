"""pytest 共通設定。

- app.config は import 時に環境変数を読むため、import 前にテスト用値を設定する
- モックサーバー (VOICEVOX/Gemini) をセッションスコープで起動する
- 再生コマンドは tmp のダミースクリプトに差し替える (実スピーカーは鳴らさない)
"""
import os, subprocess, sys, time, urllib.request
from pathlib import Path
import pytest

API_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(API_DIR))
VV_PORT, GEMINI_PORT = 50121, 50122

os.environ.setdefault("VOICEVOX_URL", f"http://127.0.0.1:{VV_PORT}")
os.environ.setdefault("GEMINI_BASE_URL", f"http://127.0.0.1:{GEMINI_PORT}")
os.environ.setdefault("GEMINI_API_KEY", "AIza-test-key")
os.environ.setdefault("PLAYBACK_COMMAND", "paplay")  # 各テストでダミーに差し替える
os.environ.setdefault("SCHEDULE_ENABLED", "false")  # テスト中は定期タスクを起動しない
os.environ.setdefault("PRESENCE_ENABLED", "false")  # テスト中はネットワーク監視を起動しない
import tempfile
os.environ.setdefault("PRESENCE_DB_PATH", str(Path(tempfile.mkdtemp()) / "presence.db"))

def _wait_ready(port: int) -> None:
    for _ in range(60):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/version", timeout=2)
            return
        except Exception:
            time.sleep(0.5)
    raise RuntimeError(f"mock server on :{port} did not start")

@pytest.fixture(scope="session", autouse=True)
def mock_servers():
    procs = []
    for port in (VV_PORT, GEMINI_PORT):
        procs.append(subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "mock_servers:app", "--port", str(port),
             "--app-dir", str(Path(__file__).parent)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
    try:
        _wait_ready(VV_PORT)
        _wait_ready(GEMINI_PORT)
        yield
    finally:
        for p in procs:
            p.terminate()

@pytest.fixture()
def play_cmd(tmp_path):
    """再生ダミーコマンド群 (成功/失敗/低速) を作り、パスを返す。"""
    def make(name: str, body: str) -> str:
        f = tmp_path / name
        f.write_text(f"#!/bin/sh\n{body}\n")
        f.chmod(0o755)
        return str(f)
    return {
        "ok": make("paplay_ok", "exit 0"),
        "ng": make("paplay_ng", "exit 1"),
        "slow": make("paplay_slow", "sleep 3; exit 0"),
    }

@pytest.fixture()
def client(play_cmd, monkeypatch):
    from fastapi.testclient import TestClient
    from app import main
    from app.config import settings
    monkeypatch.setattr(settings, "playback_command", play_cmd["ok"])
    with TestClient(main.app) as c:
        yield c

@pytest.fixture()
def main_mod():
    from app import main
    return main

@pytest.fixture()
def make_runtime(tmp_path):
    """サービス単体テスト用に、依存を差し替えた Runtime を組み立てるファクトリ。"""
    def make(settings=None, queue=None, presence_store=None, presence_tracker=None):
        from app.config import Settings
        from app.runtime import Runtime
        from app.services.presence import PresenceStore, PresenceTracker
        from app.state_machine import AnnounceQueue
        return Runtime(
            settings=settings if settings is not None else Settings(),
            http=None,  # サービス単体テストでは外部接続を使わない
            queue=queue if queue is not None else AnnounceQueue(),
            presence_store=(presence_store if presence_store is not None
                            else PresenceStore(tmp_path / "runtime.db")),
            presence_tracker=(presence_tracker if presence_tracker is not None
                              else PresenceTracker()),
        )
    return make
