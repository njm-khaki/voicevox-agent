"""ネットワークスキャンによる在席検出。

検出方式: ARPスキャン。ICMP (ping) はスマホのスリープ時に応答しないことが
多いが、ARP は Wi-Fi の低電力状態でも応答しやすい。スキャンは arp-scan
バイナリ (実機確認に使うのと同じツール) を主方式とし、使えない場合は
自前実装、それも権限で失敗する場合は ICMP エコー + /proc/net/arp へ
フォールバックする。
"""
import ipaddress, logging, os, re, socket, struct, subprocess, time
from pathlib import Path

log = logging.getLogger("voicevox_agent.presence")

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
