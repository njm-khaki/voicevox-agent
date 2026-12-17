"""環境変数からの設定読み込みを集約する。

設定値は Settings にまとめ、lifespan で生成する Runtime 経由で各サービスへ渡す。
テストでは settings オブジェクトのフィールドを monkeypatch で差し替えられる。
"""
import os
from dataclasses import dataclass, field
from pathlib import Path

def _parse_speaker_id(raw: str | None) -> int | None:
    """環境変数の話者IDを解釈する。空欄・不正値は None (= ランダム) とみなす。"""
    try:
        return int(raw) if raw is not None else None
    except ValueError:
        return None

def parse_hhmm(value: str) -> tuple[int, int]:
    parts = value.strip().split(":")
    if len(parts) != 2:
        raise ValueError(f"時刻は HH:MM 形式で指定してください: {value!r}")
    hour, minute = int(parts[0]), int(parts[1])
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"時刻が範囲外です: {value!r}")
    return hour, minute

def _env_bool(name: str, default: bool = True) -> bool:
    return os.getenv(name, "true" if default else "false").lower() in ("1", "true", "yes")

@dataclass
class Settings:
    voicevox_url: str = "http://voicevox:50021"
    # Gemini API (APIキーは .env の GEMINI_API_KEY で指定する)
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.8-flash"
    gemini_base_url: str = "https://generativelanguage.googleapis.com"
    gemini_max_output_tokens: int = 16384
    gemini_thinking_level: str = ""  # 例: MEDIUM (Hydrogen では思考が出力予算を消費するため、原稿生成では MEDIUM 推奨)
    max_text_chars: int = 1000
    synthesis_chunk_chars: int = 100  # 合成1回あたりの上限文字数 (長文合成の失敗回避)
    default_speaker_id: int | None = None  # None = ランダム
    audio_tmp_dir: Path = Path("/tmp/audio")
    playback_command: str = "paplay"
    # JOB_TIMEOUT_SEC は「処理時間」のみの期限であり、キュー待ち時間は含めない
    job_timeout_sec: int = 600
    # 定期タスク: 毎朝の目覚まし + 今日のニュース (話者は既定でランダム)
    schedule_enabled: bool = True
    schedule_hour: int = 7
    schedule_minute: int = 0
    schedule_timezone: str = "Asia/Tokyo"
    schedule_speaker_name: str = ""  # 空 = 毎回ランダム
    schedule_speaker_style: str = "ノーマル"
    schedule_grace_minutes: int = 10
    schedule_prompt: str = ("目覚ましの挨拶をしてください。元気よく「おはよう」と呼びかけ、"
                            "今日の主要なニュースを調べて3つほど簡潔に伝え、最後に今日一日への応援の言葉を添えてください")
    # 入退室管理 (デバイスのネットワーク接続監視)
    presence_enabled: bool = True
    presence_scan_interval_sec: float = 20
    presence_leave_aging_sec: float = 180
    presence_return_confirm_scans: int = 2
    presence_subnet: str = ""  # 空 = 自動検出 (/24)
    presence_db_path: Path = Path("/data/presence.db")
    presence_speaker_name: str = ""  # 空 = 毎回ランダム
    presence_speaker_style: str = "ノーマル"
    cors_origins: list[str] = field(default_factory=lambda: ["http://localhost:5173"])

    @classmethod
    def from_env(cls) -> "Settings":
        hour, minute = parse_hhmm(os.getenv("SCHEDULE_TIME", "07:00"))
        return cls(
            voicevox_url=os.getenv("VOICEVOX_URL", "http://voicevox:50021"),
            gemini_api_key=os.getenv("GEMINI_API_KEY", ""),
            gemini_model=os.getenv("GEMINI_MODEL", "gemini-3.8-flash"),
            gemini_base_url=os.getenv("GEMINI_BASE_URL", "https://generativelanguage.googleapis.com"),
            gemini_max_output_tokens=int(os.getenv("GEMINI_MAX_OUTPUT_TOKENS", "16384")),
            gemini_thinking_level=os.getenv("GEMINI_THINKING_LEVEL", ""),
            max_text_chars=int(os.getenv("MAX_TEXT_CHARS", "1000")),
            synthesis_chunk_chars=int(os.getenv("SYNTHESIS_CHUNK_CHARS", "100")),
            default_speaker_id=_parse_speaker_id(os.getenv("DEFAULT_SPEAKER_ID", "")),
            audio_tmp_dir=Path(os.getenv("AUDIO_TMP_DIR", "/tmp/audio")),
            playback_command=os.getenv("PLAYBACK_COMMAND", "paplay"),
            job_timeout_sec=int(os.getenv("JOB_TIMEOUT_SEC", "600")),
            schedule_enabled=_env_bool("SCHEDULE_ENABLED"),
            schedule_hour=hour,
            schedule_minute=minute,
            schedule_timezone=os.getenv("SCHEDULE_TIMEZONE", "Asia/Tokyo"),
            schedule_speaker_name=os.getenv("SCHEDULE_SPEAKER_NAME", ""),
            schedule_speaker_style=os.getenv("SCHEDULE_SPEAKER_STYLE", "ノーマル"),
            schedule_grace_minutes=int(os.getenv("SCHEDULE_GRACE_MINUTES", "10")),
            schedule_prompt=os.getenv("SCHEDULE_PROMPT", cls.schedule_prompt),
            presence_enabled=_env_bool("PRESENCE_ENABLED"),
            presence_scan_interval_sec=int(os.getenv("PRESENCE_SCAN_INTERVAL_SEC", "20")),
            presence_leave_aging_sec=float(os.getenv("PRESENCE_LEAVE_AGING_SEC", "180")),
            presence_return_confirm_scans=int(os.getenv("PRESENCE_RETURN_CONFIRM_SCANS", "2")),
            presence_subnet=os.getenv("PRESENCE_SUBNET", ""),
            presence_db_path=Path(os.getenv("PRESENCE_DB_PATH", "/data/presence.db")),
            presence_speaker_name=os.getenv("PRESENCE_SPEAKER_NAME", ""),
            presence_speaker_style=os.getenv("PRESENCE_SPEAKER_STYLE", "ノーマル"),
            cors_origins=[o.strip() for o in os.getenv("CORS_ORIGINS", "http://localhost:5173").split(",") if o.strip()],
        )

# プロセス全体で使う設定。lifespan がこのインスタンスを Runtime に入れて各所へ渡す
settings = Settings.from_env()
