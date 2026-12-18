"""入退室管理の永続化 (SQLite): デバイス登録・在席状態・入退室履歴・日別集計。

Docker の名前付きボリューム上に置くため、コンテナを落としても保持される。
"""
import sqlite3, threading, time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.services.presence.mac import normalize_mac

@dataclass(frozen=True)
class DeviceRecord:
    """登録端末と在席状態。境界の外へは型付きで渡し、0/1 や dict の解釈を
    受け手に再判定させない（present は None=未確認 / True=在室 / False=外出）。"""
    id: int
    mac: str
    name: str
    is_owner: bool
    present: bool | None
    left_at: float | None
    last_seen: float | None

@dataclass(frozen=True)
class OwnerStatus:
    """オーナー端末の在席集計（目覚ましの実行可否判定の材料）。"""
    owners: int
    home: int
    unknown: int

class PresenceStore:
    def __init__(self, db_path: Path) -> None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock, self._conn:
            self._conn.executescript("""
            CREATE TABLE IF NOT EXISTS devices (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                mac TEXT NOT NULL UNIQUE,
                name TEXT NOT NULL,
                is_owner INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS presence_state (
                mac TEXT PRIMARY KEY,
                present INTEGER NOT NULL,
                left_at REAL,
                last_seen REAL);
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                mac TEXT NOT NULL, name TEXT NOT NULL, kind TEXT NOT NULL,
                at REAL NOT NULL, absence_sec REAL);
            CREATE INDEX IF NOT EXISTS idx_events_at ON events(at);
            """)
            # 既存DBへのマイグレーション (is_owner 列が無い旧バージョンから)
            columns = {r["name"] for r in self._conn.execute("PRAGMA table_info(devices)")}
            if "is_owner" not in columns:
                self._conn.execute(
                    "ALTER TABLE devices ADD COLUMN is_owner INTEGER NOT NULL DEFAULT 0")

    def list_devices(self) -> list[DeviceRecord]:
        with self._lock:
            rows = self._conn.execute(
                """SELECT d.id, d.mac, d.name, d.is_owner, d.created_at,
                          s.present AS present, s.left_at AS left_at, s.last_seen AS last_seen
                   FROM devices d LEFT JOIN presence_state s ON s.mac = d.mac
                   ORDER BY d.id""").fetchall()
        return [DeviceRecord(
            id=r["id"], mac=r["mac"], name=r["name"], is_owner=bool(r["is_owner"]),
            present=None if r["present"] is None else bool(r["present"]),
            left_at=r["left_at"], last_seen=r["last_seen"]) for r in rows]

    def get_device(self, device_id: int) -> DeviceRecord | None:
        return next((d for d in self.list_devices() if d.id == device_id), None)

    def add_device(self, mac: str, name: str, is_owner: bool = False) -> DeviceRecord:
        try:
            with self._lock, self._conn:
                cur = self._conn.execute(
                    "INSERT INTO devices (mac, name, is_owner, created_at) VALUES (?, ?, ?, ?)",
                    (mac, name, 1 if is_owner else 0, time.time()))
                device_id = cur.lastrowid
        except sqlite3.IntegrityError:
            raise ValueError(f"MACアドレス {mac} は既に登録されています")
        return next(d for d in self.list_devices() if d.id == device_id)

    def update_device(self, device_id: int, name: str, is_owner: bool = False) -> DeviceRecord | None:
        """氏名とオーナー区分を変更する。対象が無ければ None。"""
        with self._lock, self._conn:
            cur = self._conn.execute(
                "UPDATE devices SET name = ?, is_owner = ? WHERE id = ?",
                (name, 1 if is_owner else 0, device_id))
            if cur.rowcount == 0:
                return None
        return next((d for d in self.list_devices() if d.id == device_id), None)

    def owner_status(self) -> OwnerStatus:
        """オーナー端末の在席状況を返す (目覚ましの実行可否判定用)。

        owners: オーナー端末の総数 / home: 在室中 / unknown: 状態未確認
        (登録直後でまだスキャンされていない等)。
        """
        with self._lock:
            rows = self._conn.execute(
                """SELECT s.present AS present
                   FROM devices d LEFT JOIN presence_state s ON s.mac = d.mac
                   WHERE d.is_owner = 1""").fetchall()
        return OwnerStatus(owners=len(rows),
                           home=sum(1 for r in rows if r["present"]),
                           unknown=sum(1 for r in rows if r["present"] is None))

    def delete_device(self, device_id: int) -> bool:
        with self._lock, self._conn:
            row = self._conn.execute("SELECT mac FROM devices WHERE id = ?", (device_id,)).fetchone()
            if row is None:
                return False
            self._conn.execute("DELETE FROM devices WHERE id = ?", (device_id,))
            self._conn.execute("DELETE FROM presence_state WHERE mac = ?", (row["mac"],))
        return True

    def get_state(self, mac: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT mac, present, left_at, last_seen FROM presence_state WHERE mac = ?",
                (mac,)).fetchone()
        return dict(row) if row else None

    def set_state(self, mac: str, present: bool, left_at: float | None, last_seen: float | None) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                """INSERT INTO presence_state (mac, present, left_at, last_seen) VALUES (?, ?, ?, ?)
                   ON CONFLICT(mac) DO UPDATE SET present = excluded.present,
                       left_at = excluded.left_at, last_seen = excluded.last_seen""",
                (mac, 1 if present else 0, left_at, last_seen))

    def record_event(self, mac: str, name: str, kind: str, at: float, absence_sec: float | None) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO events (mac, name, kind, at, absence_sec) VALUES (?, ?, ?, ?, ?)",
                (mac, name, kind, at, absence_sec))

    @staticmethod
    def _event_filter(mac: str | None, since: float | None,
                      until: float | None) -> tuple[str, list]:
        conditions: list[str] = []
        params: list = []
        if mac is not None:
            conditions.append("mac = ?"); params.append(mac)
        if since is not None:
            conditions.append("at >= ?"); params.append(since)
        if until is not None:
            conditions.append("at < ?"); params.append(until)
        where = f" WHERE {' AND '.join(conditions)}" if conditions else ""
        return where, params

    def list_events(self, limit: int = 50, mac: str | None = None,
                    since: float | None = None, until: float | None = None,
                    offset: int = 0) -> list[dict]:
        """入退室履歴を新しい順に返す。since 以上・until 未満 (epoch秒) で期間を絞り込める。"""
        where, params = self._event_filter(mac, since, until)
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, mac, name, kind, at, absence_sec FROM events"
                f"{where} ORDER BY at DESC, id DESC LIMIT ? OFFSET ?",
                (*params, limit, offset)).fetchall()
        return [dict(r) for r in rows]

    def list_events_page(self, limit: int = 50, mac: str | None = None,
                         since: float | None = None, until: float | None = None,
                         offset: int = 0) -> tuple[list[dict], int]:
        """ページ分の一覧と絞り込み後の総件数を返す。

        両者を同一ロック内で取得し、同時挿入で総件数とページ内容がずれないようにする。
        """
        where, params = self._event_filter(mac, since, until)
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, mac, name, kind, at, absence_sec FROM events"
                f"{where} ORDER BY at DESC, id DESC LIMIT ? OFFSET ?",
                (*params, limit, offset)).fetchall()
            row = self._conn.execute(
                f"SELECT COUNT(*) AS n FROM events{where}", params).fetchone()
        return [dict(r) for r in rows], int(row["n"])

    def daily_absence(self, mac: str | None = None,
                      since: float | None = None,
                      until: float | None = None) -> list[dict]:
        """日別 (日本時間) の外出時間合計を返す。

        日付を跨ぐ外出は、退出から帰宅までの区間を日本時間の日ごとに分割して計上する
        (例: 20:00退出・翌8:00帰宅なら当日に4時間・翌日に8時間)。
        count は帰宅した日に数える。外出中の分や外出時間が不明な分は含まない。
        期間指定時は、期間と重なる区間だけを切り取って計上する。
        """
        conditions = ["kind = 'returned'", "absence_sec IS NOT NULL"]
        params: list = []
        if mac is not None:
            conditions.append("mac = ?"); params.append(mac)
        if since is not None:
            conditions.append("at >= ?"); params.append(since)         # 帰宅が期間開始以降（履歴APIの since 境界と一致）
        if until is not None:
            conditions.append("at - absence_sec < ?"); params.append(until)  # 退出が期間終了より前
        with self._lock:
            rows = self._conn.execute(
                "SELECT mac, name, at, absence_sec FROM events"
                f" WHERE {' AND '.join(conditions)} ORDER BY at", params).fetchall()
        jst = timezone(timedelta(hours=9))
        totals: dict[str, float] = {}
        counts: dict[str, int] = {}
        bands: dict[str, list[list[float]]] = {}
        device_bands: dict[str, dict[str, list[list[float]]]] = {}
        device_names: dict[str, str] = {}
        for r in rows:
            end = float(r["at"])
            # 異常な外出時間で日分割ループが暴走しないよう、最大でも約10年分に丸める
            start = end - min(max(float(r["absence_sec"]), 0.0), 3660 * 86400.0)
            if since is not None:
                start = max(start, since)
            if until is not None:
                end = min(end, until)
            return_day = datetime.fromtimestamp(float(r["at"]), jst).date().isoformat()
            if (since is None or float(r["at"]) >= since) and (until is None or float(r["at"]) < until):
                counts[return_day] = counts.get(return_day, 0) + 1
                totals.setdefault(return_day, 0.0)   # 外出0秒でも帰宅回数を落とさない
            cursor = start
            while cursor < end:
                day_start = datetime.fromtimestamp(cursor, jst).replace(
                    hour=0, minute=0, second=0, microsecond=0)
                next_day = (day_start + timedelta(days=1)).timestamp()
                segment_end = min(end, next_day)
                day = day_start.date().isoformat()
                totals[day] = totals.get(day, 0.0) + (segment_end - cursor)
                # 時間帯グラフ用に、その日の0時からの秒で区間を残す
                day_ts = day_start.timestamp()
                bands.setdefault(day, []).append([cursor - day_ts, segment_end - day_ts])
                device_bands.setdefault(day, {}).setdefault(r["mac"], []).append(
                    [cursor - day_ts, segment_end - day_ts])
                device_names[r["mac"]] = r["name"]
                cursor = segment_end
        def merge(intervals: list[list[float]]) -> list[list[float]]:
            out: list[list[float]] = []
            for a, b in sorted(intervals):
                if out and a <= out[-1][1]:
                    out[-1][1] = max(out[-1][1], b)
                else:
                    out.append([a, b])
            return out
        # 合計は統合後の時間帯から求める。複数端末が同時刻に外出していても
        # 二重に数えず、「その日に外出していた時間」として1日分を超えない。
        # 合計は秒のまま求め、表示用の intervals だけ分に換算して小数1桁に丸める。
        # devices は端末ごとの時間帯で、グラフの色分けと凡例に使う
        def minutes(intervals: list[list[float]]) -> list[list[float]]:
            # 端末別時間はフロントエンドで秒に換算されるため、表示用の丸めはしない
            # (0.1分単位だと最大6秒ずれ、短い外出が0秒になる)。浮動小数点の
            # ノイズだけ小数4桁で落とす (誤差は最大0.003秒)
            return [[round(a / 60, 4), round(b / 60, 4)] for a, b in intervals]
        return [{"date": day,
                 "absence_sec": sum(b - a for a, b in merge(bands.get(day, []))),
                 "count": counts.get(day, 0),
                 "intervals": minutes(merge(bands.get(day, []))),
                 "devices": [{"mac": m, "name": device_names.get(m, m),
                              "intervals": minutes(merge(iv))}
                             for m, iv in sorted(device_bands.get(day, {}).items())]}
                for day in sorted(totals)]
