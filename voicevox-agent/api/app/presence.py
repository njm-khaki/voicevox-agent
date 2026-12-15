"""入退室管理: 登録デバイス (MACアドレス) のネットワーク接続状況を監視する。

- 検出方式: ARPスキャン (arp-scan 相当)。ICMP (ping) はスマホのスリープ時に
  応答しないことが多いが、ARP は Wi-Fi の低電力状態でも応答しやすいため、
  在席検出には ARP の方が信頼できる。AF_PACKET が使えない環境では
  スキャンは arp-scan バイナリ (実機確認に使うのと同じツール) を主方式とし、
  使えない場合は自前実装、それも権限で失敗する場合は
  ICMP エコー + /proc/net/arp へフォールバックする。
- 誤判定対策: 退出は「不在がエージング時間 (既定180秒) 継続したら」と時間で判断し、
  スキャン間隔の変更に影響されない。復帰は連続検出 (既定2回) で確定し、
  電波の揺らぎによる入退室のフラッピングを防ぐ。
- 永続化: デバイス登録・在席状態・退出時刻・入退室履歴を SQLite に保存する
  (Docker の名前付きボリューム上に置くため、コンテナを落としても保持される)。
"""
import ipaddress, logging, os, re, socket, sqlite3, struct, subprocess, threading, time
from datetime import datetime, timedelta, timezone
from typing import TypedDict
from pathlib import Path

log = logging.getLogger("voicevox_agent.presence")

# ---------- MACアドレス ----------
_MAC_PATTERNS = [
    re.compile(r"^[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}$"),
    re.compile(r"^[0-9A-Fa-f]{2}(-[0-9A-Fa-f]{2}){5}$"),
    re.compile(r"^[0-9A-Fa-f]{12}$"),
]

def normalize_mac(raw: str) -> str | None:
    """コロン/ハイフン区切り・区切りなしを受け付け、aa:bb:cc:dd:ee:ff 形式に正規化する。"""
    if not isinstance(raw, str):
        return None
    value = raw.strip()
    if not any(p.match(value) for p in _MAC_PATTERNS):
        return None
    digits = re.sub(r"[^0-9A-Fa-f]", "", value).lower()
    return ":".join(digits[i:i + 2] for i in range(0, 12, 2))

# ---------- 外出時間の読み上げ表記 ----------
def format_absence(seconds: float | None) -> str:
    """秒数を読み上げに適した表記にする。例: 45分 / 3時間20分 / 1日と2時間。"""
    if seconds is None:
        return ""
    total_minutes = int(seconds // 60)
    if total_minutes < 1:
        return "わずかな時間"
    days, rem = divmod(total_minutes, 24 * 60)
    if days >= 365:
        years, rem_days = divmod(days, 365)
        months = rem_days // 30
        return f"約{years}年" + (f"と{months}か月" if months else "")
    hours, minutes = divmod(rem, 60)
    rest = (f"{hours}時間" if hours else "") + (f"{minutes}分" if minutes else "")
    if days:
        return f"{days}日と{rest}" if rest else f"{days}日"
    return rest

# ---------- 在席状態トラッカー (純粋ロジック) ----------
class _TrackerState(TypedDict):
    present: bool
    left_at: float | None
    first_missed_at: float | None
    hits: int

class PresenceTracker:
    """スキャン結果の列から入退室イベントを抽出する。

    observe() の戻り値: None / ("left", left_at) / ("returned", left_at)
    left_at は退出イベントでは「退出時刻」、復帰イベントでは「外出開始時刻」。

    判定ポリシー:
    - 退出: 不在が leave_aging_sec 秒継続したら確定する (回数ではなく時間で数える
      ため、スキャン間隔を変えても誤判定の起きやすさは変わらない)。
      退出時刻は「最初に不在を観測した時刻」とする
    - 復帰: return_confirm_scans 回の連続検出で確定する (1回だけの瞬間的な
      検出では復帰とせず、玄関付近の電波の揺らぎによるフラッピングを防ぐ)
    - 初回観測はベースラインとして無言で状態を確定する (起動時の誤アナウンス防止)
    """

    def __init__(self, leave_aging_sec: float = 180.0, return_confirm_scans: int = 2) -> None:
        self.leave_aging_sec = leave_aging_sec
        self.return_confirm_scans = max(1, return_confirm_scans)
        self._state: dict[str, _TrackerState] = {}

    def seed(self, mac: str, present: bool, left_at: float | None) -> None:
        """永続化された状態で初期化する (再起動後も退出時刻を引き継ぐ)。"""
        self._state[mac] = {"present": present, "left_at": left_at,
                            "first_missed_at": None, "hits": 0}

    def is_known(self, mac: str) -> bool:
        return mac in self._state

    def forget(self, mac: str) -> None:
        """デバイス削除時に呼ぶ。残っていると再登録時に古い退出時刻で誤計算する。"""
        self._state.pop(mac, None)

    def current(self, mac: str) -> tuple[bool, float | None] | None:
        """現在の (present, left_at) を返す。未観測は None。"""
        st = self._state.get(mac)
        if st is None:
            return None
        return st["present"], st["left_at"]

    def observe(self, mac: str, seen: bool, now: float) -> tuple[str, float | None] | None:
        st = self._state.get(mac)
        if st is None:
            self._state[mac] = {"present": seen, "left_at": None if seen else now,
                                "first_missed_at": None, "hits": 0}
            return None
        if seen:
            st["first_missed_at"] = None  # 見えたらエージングはリセット
            if st["present"]:
                st["hits"] = 0
                return None
            st["hits"] += 1
            if st["hits"] >= self.return_confirm_scans:
                st["present"] = True
                st["hits"] = 0
                left_at, st["left_at"] = st["left_at"], None
                return ("returned", left_at)
            return None
        st["hits"] = 0
        if not st["present"]:
            return None
        first_missed = st["first_missed_at"]
        if first_missed is None:
            first_missed = now
            st["first_missed_at"] = now
        if now - first_missed >= self.leave_aging_sec:
            st["present"] = False
            st["first_missed_at"] = None
            st["left_at"] = first_missed
            return ("left", first_missed)
        return None

# ---------- 永続化 (SQLite) ----------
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

    def list_devices(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                """SELECT d.id, d.mac, d.name, d.is_owner, d.created_at,
                          s.present AS present, s.left_at AS left_at, s.last_seen AS last_seen
                   FROM devices d LEFT JOIN presence_state s ON s.mac = d.mac
                   ORDER BY d.id""").fetchall()
        return [dict(r) for r in rows]

    def get_device(self, device_id: int) -> dict | None:
        return next((d for d in self.list_devices() if d["id"] == device_id), None)

    def add_device(self, mac: str, name: str, is_owner: bool = False) -> dict:
        try:
            with self._lock, self._conn:
                cur = self._conn.execute(
                    "INSERT INTO devices (mac, name, is_owner, created_at) VALUES (?, ?, ?, ?)",
                    (mac, name, 1 if is_owner else 0, time.time()))
                device_id = cur.lastrowid
        except sqlite3.IntegrityError:
            raise ValueError(f"MACアドレス {mac} は既に登録されています")
        return next(d for d in self.list_devices() if d["id"] == device_id)

    def update_device(self, device_id: int, name: str, is_owner: bool = False) -> dict | None:
        """氏名とオーナー区分を変更する。対象が無ければ None。"""
        with self._lock, self._conn:
            cur = self._conn.execute(
                "UPDATE devices SET name = ?, is_owner = ? WHERE id = ?",
                (name, 1 if is_owner else 0, device_id))
            if cur.rowcount == 0:
                return None
        return next((d for d in self.list_devices() if d["id"] == device_id), None)

    def owner_status(self) -> dict:
        """オーナー端末の在席状況を返す (目覚ましの実行可否判定用)。

        owners: オーナー端末の総数 / home: 在室中 / unknown: 状態未確認
        (登録直後でまだスキャンされていない等)。
        """
        with self._lock:
            rows = self._conn.execute(
                """SELECT s.present AS present
                   FROM devices d LEFT JOIN presence_state s ON s.mac = d.mac
                   WHERE d.is_owner = 1""").fetchall()
        return {"owners": len(rows),
                "home": sum(1 for r in rows if r["present"]),
                "unknown": sum(1 for r in rows if r["present"] is None)}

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
                "SELECT at, absence_sec FROM events"
                f" WHERE {' AND '.join(conditions)} ORDER BY at", params).fetchall()
        jst = timezone(timedelta(hours=9))
        totals: dict[str, float] = {}
        counts: dict[str, int] = {}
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
                cursor = segment_end
        return [{"date": day, "absence_sec": totals[day],
                 "count": counts.get(day, 0)} for day in sorted(totals)]

# ---------- ネットワークスキャン ----------
ETH_P_ARP = 0x0806

def build_arp_request(src_mac: bytes, src_ip: str, target_ip: str) -> bytes:
    eth = b"\xff" * 6 + src_mac + struct.pack("!H", ETH_P_ARP)
    arp = (struct.pack("!HHBBH", 1, 0x0800, 6, 4, 1) + src_mac
           + socket.inet_aton(src_ip) + b"\x00" * 6 + socket.inet_aton(target_ip))
    return eth + arp

def parse_arp_frame(frame: bytes) -> tuple[str, str] | None:
    """ARP Reply フレームから (送信元IP, 送信元MAC) を取り出す。対象外は None。"""
    if len(frame) < 42:
        return None
    if struct.unpack("!H", frame[12:14])[0] != ETH_P_ARP:
        return None
    if struct.unpack("!H", frame[20:22])[0] != 2:  # opcode: reply
        return None
    mac = ":".join(f"{b:02x}" for b in frame[22:28])
    ip = ".".join(str(b) for b in frame[28:32])
    return ip, mac

def _default_iface(route_text: str) -> str | None:
    """route テーブル文字列から、メトリクス最小のデフォルトルートの IF 名を返す。"""
    best: tuple[int, str] | None = None
    for line in route_text.splitlines()[1:]:
        fields = line.split()
        if len(fields) >= 7 and fields[1] == "00000000":  # デフォルトルート
            try:
                metric = int(fields[6])
            except ValueError:
                metric = 0
            if best is None or metric < best[0]:
                best = (metric, fields[0])
    return best[1] if best else None

def detect_lan() -> tuple[str, str, str, int]:
    """(インターフェース名, 自IP, 自MAC, プレフィックス長) を検出する。既定は /24。"""
    iface = _default_iface(Path("/proc/net/route").read_text())
    if iface is None:
        raise RuntimeError("デフォルトルートのインターフェースが見つかりません")
    import fcntl
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        ip = socket.inet_ntoa(fcntl.ioctl(s.fileno(), 0x8915,  # SIOCGIFADDR
            struct.pack("256s", iface[:15].encode()))[20:24])
    finally:
        s.close()
    mac = Path(f"/sys/class/net/{iface}/address").read_text().strip()
    return iface, ip, mac, 24

_ARP_SCAN_LINE = re.compile(r"^(\d{1,3}(?:\.\d{1,3}){3})\s+([0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){5})\b")


def parse_arp_scan_output(text: str) -> dict[str, str]:
    """arp-scan の標準出力を {ip: mac} に変換する。

    出力例 (タブ区切り。ヘッダ/フッタ行や (DUP: n) 行も混ざるため行頭パターンで拾う):
        192.168.0.1\t6c:4c:bc:18:ba:0d\t(Unknown)
        192.168.0.15\t4e:e5:7b:e1:28:1e\t(Unknown: locally administered)
    """
    result: dict[str, str] = {}
    for line in text.splitlines():
        m = _ARP_SCAN_LINE.match(line)
        if m:
            result[m.group(1)] = m.group(2).lower()
    return result


def _arp_scan_tool_sync(iface: str, network: str) -> dict[str, str]:
    """arp-scan バイナリでスキャンする。失敗時は OSError を送出する。"""
    cmd = ["arp-scan", "--interface", iface, "--numeric",
           "--timeout=400", "--retry=2", network]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    found = parse_arp_scan_output(proc.stdout)
    if proc.returncode != 0 and not found:
        raise OSError(f"arp-scan failed (rc={proc.returncode}): {proc.stderr.strip()[:200]}")
    return found


def _arp_scan_sync(iface: str, src_ip: str, src_mac: bytes, targets: list[str],
                   timeout: float, passes: int = 2) -> dict[str, str]:
    """ARP リクエストを passes 回に分けて送り、応答を集める。

    Wi-Fi ではブロードキャストの取りこぼしや端末の省電力応答遅延があるため、
    1回だけの送信＋短い受信窓では検出漏れしやすい。複数パスに分け、
    個別の送信エラー (バッファ不足等) では全体を中断しない。
    """
    found: dict[str, str] = {}
    send_errors = 0
    sock = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(ETH_P_ARP))
    try:
        sock.bind((iface, 0))
        sock.settimeout(0.25)
        start = time.monotonic()
        for i in range(passes):
            for target in targets:
                try:
                    sock.sendto(build_arp_request(src_mac, src_ip, target), (iface, 0))
                except OSError:
                    send_errors += 1
            deadline = start + timeout * (i + 1) / passes
            while time.monotonic() < deadline:
                try:
                    frame = sock.recv(2048)
                except socket.timeout:
                    continue
                parsed = parse_arp_frame(frame)
                if parsed:
                    found[parsed[0]] = parsed[1]
    finally:
        sock.close()
    if send_errors:
        log.warning("arp scan: %d 件の送信に失敗しました (継続します)", send_errors)
    return found

def _icmp_checksum(data: bytes) -> int:
    if len(data) % 2:
        data += b"\x00"
    total = sum(struct.unpack(f"!{len(data) // 2}H", data))
    total = (total >> 16) + (total & 0xFFFF)
    total += total >> 16
    return ~total & 0xFFFF

def _ping_sweep_sync(targets: list[str], timeout: float) -> set[str]:
    """ICMP エコーを一斉送信し、応答したIPの集合を返す (フォールバック用)。"""
    ident = struct.unpack("H", struct.pack("H", 0x4D4F))[0]  # 任意の識別子
    header = struct.pack("!BBHHH", 8, 0, 0, ident, 1)
    checksum = _icmp_checksum(header)
    packet = struct.pack("!BBHHH", 8, 0, checksum, ident, 1)
    responders: set[str] = set()
    sock = socket.socket(socket.AF_INET, socket.SOCK_RAW, socket.IPPROTO_ICMP)
    try:
        sock.settimeout(0.25)
        for target in targets:
            sock.sendto(packet, (target, 0))
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                data, addr = sock.recvfrom(2048)
            except socket.timeout:
                continue
            if data[20] == 0:  # ICMP Echo Reply
                responders.add(addr[0])
    finally:
        sock.close()
    return responders

def _read_arp_table() -> dict[str, str]:
    result: dict[str, str] = {}
    try:
        lines = Path("/proc/net/arp").read_text().splitlines()[1:]
    except OSError:
        return result
    for line in lines:
        fields = line.split()
        if len(fields) >= 4 and int(fields[2], 16) & 0x2 and fields[3] != "00:00:00:00:00:00":
            result[fields[0]] = fields[3].lower()
    return result

def scan_present_macs(subnet: str | None = None) -> set[str]:
    """LAN をスキャンし、現在接続している MAC アドレスの集合を返す (同期処理)。
    arp-scan バイナリを主方式とし、自前 ARP スキャン → ICMP + ARP テーブル →
    ARP テーブルのみの順にフォールバックする。"""
    iface, src_ip, src_mac_str, prefix = detect_lan()
    network = ipaddress.ip_network(subnet or f"{src_ip}/{prefix}", strict=False)
    targets = [str(ip) for ip in network.hosts()]
    src_mac = bytes(int(x, 16) for x in src_mac_str.split(":"))
    try:
        ip_to_mac: dict[str, str] | None = None
        engine = "python"
        if os.getenv("PRESENCE_SCAN_ENGINE", "arp-scan") != "python":
            try:
                ip_to_mac = _arp_scan_tool_sync(iface, str(network))
                engine = "arp-scan"
            except (OSError, subprocess.SubprocessError) as e:
                log.warning("arp-scan を使えません (%s)。Python 実装にフォールバックします", e)
        if ip_to_mac is None:
            ip_to_mac = _arp_scan_sync(iface, src_ip, src_mac, targets, timeout=4.0)
        macs = set(ip_to_mac.values())
        table = _read_arp_table()
        table_macs = sorted({table[ip] for ip in targets if ip in table})
        log.info("scan engine=%s iface=%s subnet=%s targets=%d found=%d macs=%s arp_table=%s",
                 engine, iface, network, len(targets), len(macs), sorted(macs), table_macs)
        return macs
    except PermissionError:
        try:
            responders = _ping_sweep_sync(targets, timeout=1.5)
            table = _read_arp_table()
            macs = {table[ip] for ip in responders if ip in table}
            log.info("scan (icmp fallback) iface=%s subnet=%s found=%d macs=%s",
                     iface, network, len(macs), sorted(macs))
            return macs
        except PermissionError:
            # raw ソケットが全面的に使えない環境 (CAP_NET_RAW が実効でない等)。
            # ARP テーブルは権限なしで読めるため、それだけで判定を継続する。
            # ホストが電話と通信 (DHCP/mDNS 等のブロードキャスト含む) した際に
            # テーブルへ載るため精度は落ちるが、検出ゼロよりはましな劣化モード。
            table = _read_arp_table()
            macs = {table[ip] for ip in targets if ip in table}
            log.warning("raw socket が使えません (CAP_NET_RAW が実効でない可能性)。"
                        "ARP テーブルのみで判定します found=%d macs=%s", len(macs), sorted(macs))
            return macs
