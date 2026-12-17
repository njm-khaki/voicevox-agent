"""API のリクエスト/レスポンスモデル (Pydantic)。"""
from datetime import datetime, timedelta, timezone

from pydantic import BaseModel, Field, model_validator

JST = timezone(timedelta(hours=9))

class Speaker(BaseModel):
    name: str; speaker_uuid: str; style_id: int; style_name: str
class AnnounceRequest(BaseModel):
    prompt: str | None = Field(default=None, min_length=1, max_length=2000, description="AIに文章を作らせる指示 (生成モード)。text とは排他で、どちらか一方を必ず指定する")
    text: str | None = Field(default=None, min_length=1, max_length=2000, description="直接読み上げる文章 (直接読み上げモード)。Gemini生成を介さずそのまま読み上げる。prompt とは排他")
    speaker_id: int | None = Field(default=None, description="VOICEVOX style id。未指定の場合は DEFAULT_SPEAKER_ID、それも無ければランダムに選ぶ")
    speed_scale: float = Field(default=1.0, ge=0.5, le=2.0)
    extra_instruction: str | None = Field(default=None, description="口調などの追加指示 (生成モードのみ)")
    use_search: bool | None = Field(default=None, description="Gemini の Google 検索グラウンディングを使うか (生成モードのみ。未指定は使う)。false にするとモデルの知識のみで生成する")

    @model_validator(mode="after")
    def _validate_mode(self):
        if bool(self.prompt) == bool(self.text):
            raise ValueError("prompt (生成モード) と text (直接読み上げモード) のどちらか一方を指定してください")
        if self.text is not None:
            if not self.text.strip():
                raise ValueError("text には読み上げる文章を指定してください")
            if self.extra_instruction is not None or self.use_search is not None:
                raise ValueError("extra_instruction / use_search は生成モード (prompt 指定時) のみ指定できます")
        elif self.prompt is not None and not self.prompt.strip():
            raise ValueError("prompt には指示内容を指定してください")
        return self
class AnnouncementError(BaseModel):
    status: int; detail: str
class AnnouncementOut(BaseModel):
    """アナウンス (読み上げジョブ) リソースの表現。"""
    id: str; state: str; source: str; mode: str
    prompt: str; speaker_id: int; speaker_name: str
    generated_text: str | None = None
    error: AnnouncementError | None = None
    created_at: str; elapsed_sec: float

class DeviceCreate(BaseModel):
    mac: str = Field(description="MACアドレス (aa:bb:cc:dd:ee:ff 形式)")
    name: str = Field(min_length=1, max_length=50, description="氏名")
    is_owner: bool = Field(default=False, description="オーナー端末かどうか。全オーナー端末が外出中だと目覚ましを実行しない (複数登録可)")
class DevicePut(BaseModel):
    """PUT 用: 変更可能な表現全体。mac は任意だが、送る場合は登録済みと一致しなければならない。"""
    name: str = Field(description="氏名 (前後の空白は除去される)")
    mac: str | None = Field(default=None, description="MACアドレス (省略時は変更なし扱い)")
    is_owner: bool = Field(default=False, description="オーナー端末かどうか (PUT は表現全体の置き換えのため、省略すると false になる)")
class DeviceOut(BaseModel):
    id: int; mac: str; name: str; is_owner: bool
    present: bool | None = None; left_at: str | None = None; last_seen: str | None = None

class PresenceEventOut(BaseModel):
    id: int; device_id: int | None = None; mac: str; name: str; kind: str
    at: str; absence_sec: float | None = None; absence_text: str | None = None

class DailyAbsenceDeviceOut(BaseModel):
    mac: str; name: str
    intervals: list[list[float]]  # この端末の外出時間帯 [開始分, 終了分]

class DailyAbsenceOut(BaseModel):
    date: str; absence_sec: float; count: int
    intervals: list[list[float]]  # 外出時間帯 [開始分, 終了分] (その日の0時から、重なりは統合済み)
    devices: list[DailyAbsenceDeviceOut]  # 端末ごとの時間帯 (色分け・凡例用)
