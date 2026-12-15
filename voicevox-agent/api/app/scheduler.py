"""定期実行の時刻計算 (純粋関数)。

「毎日 HH:MM に実行する」ための次回実行時刻の算出だけを切り出し、テスト可能にする。
実際の発火 (キューへの投入) は main.py の scheduler_loop が担う。

- 予定時刻前なら当日の予定時刻
- 予定時刻を過ぎていてもグレース時間内なら当日分として即時実行する
  (コンテナ再起動が 7:00 直後だった場合に、その日の目覚ましを落とさないため)
- 既に当日分を実行済みなら翌日
"""
from datetime import date, datetime, timedelta

def parse_hhmm(value: str) -> tuple[int, int]:
    parts = value.strip().split(":")
    if len(parts) != 2:
        raise ValueError(f"時刻は HH:MM 形式で指定してください: {value!r}")
    hour, minute = int(parts[0]), int(parts[1])
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"時刻が範囲外です: {value!r}")
    return hour, minute

def compute_next_fire(now: datetime, hour: int, minute: int,
                      grace_minutes: int, last_fired: date | None) -> datetime:
    """次に発火すべき日時を返す (now と同じタイムゾーンの aware datetime)。"""
    today_fire = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if last_fired == today_fire.date():
        return today_fire + timedelta(days=1)
    if now < today_fire:
        return today_fire
    if now - today_fire <= timedelta(minutes=grace_minutes):
        return today_fire  # 過ぎているがグレース内: ループ側で即時発火する
    return today_fire + timedelta(days=1)

def owner_gate_allows(owners: int, home: int, unknown: int) -> bool:
    """オーナー在席状況から目覚ましを実行してよいかを判定する。

    - オーナー端末が未登録なら常時実行 (機能はオプトイン。既存利用者の目覚ましを止めない)
    - 1台でも在室中なら実行
    - 状態未確認のオーナー端末がある場合も実行する (不確実な情報で目覚ましを落とさない。
      鳴りすぎより鳴らない方が実害が大きいため)
    - 全オーナー端末が外出確定の場合のみ実行しない
    """
    return owners == 0 or home > 0 or unknown > 0
