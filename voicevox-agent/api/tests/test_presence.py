"""入退室管理の単体テスト (実ネットワークには接続しない)。"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.prompts import format_absence
from app.services.presence import PresenceMonitor, PresenceStore, PresenceTracker, normalize_mac
from app.services.presence.scan import _icmp_checksum, build_arp_request, parse_arp_frame
from app.services.speakers import SpeakerService

def test_normalize_mac():
    assert normalize_mac("AA:BB:CC:DD:EE:FF") == "aa:bb:cc:dd:ee:ff"
    assert normalize_mac("aa-bb-cc-dd-ee-ff") == "aa:bb:cc:dd:ee:ff"
    assert normalize_mac("AABBCCDDEEFF") == "aa:bb:cc:dd:ee:ff"
    assert normalize_mac("aa:bb:cc:dd:ee") is None
    assert normalize_mac("zz:bb:cc:dd:ee:ff") is None
    assert normalize_mac("") is None

def test_format_absence():
    assert format_absence(30) == "わずかな時間"
    assert format_absence(45 * 60) == "45分"
    assert format_absence(3 * 3600 + 20 * 60) == "3時間20分"
    assert format_absence(2 * 3600) == "2時間"
    assert format_absence(26 * 3600) == "1日と2時間"
    assert format_absence(None) == ""

def test_tracker_baseline_is_silent():
    t = PresenceTracker()
    assert t.observe("m1", True, 100.0) is None    # 初回観測は通知しない
    assert t.observe("m2", False, 100.0) is None

def test_tracker_leave_after_aging_time():
    t = PresenceTracker(leave_aging_sec=90)
    t.observe("m", True, 0.0)
    assert t.observe("m", False, 30.0) is None
    assert t.observe("m", False, 60.0) is None     # 不在が60秒ではまだ退出にしない
    assert t.observe("m", True, 90.0) is None      # 途中で見えたらエージングリセット
    assert t.observe("m", False, 120.0) is None
    assert t.observe("m", False, 200.0) is None    # 不在80秒
    event = t.observe("m", False, 210.0)           # 不在が90秒継続して退出確定
    assert event == ("left", 120.0)                # 退出時刻は最初に不在だった時刻
    assert t.observe("m", False, 240.0) is None    # 退出後の不在は通知しない

def test_tracker_return_reports_left_time():
    t = PresenceTracker(leave_aging_sec=10, return_confirm_scans=1)
    t.observe("m", True, 0.0)
    t.observe("m", False, 10.0)
    assert t.observe("m", False, 20.0) == ("left", 10.0)
    event = t.observe("m", True, 3610.0)
    assert event == ("returned", 10.0)             # 外出開始時刻が返る

def test_tracker_return_requires_consecutive_sightings():
    t = PresenceTracker(leave_aging_sec=10, return_confirm_scans=2)
    t.observe("m", True, 0.0)
    t.observe("m", False, 10.0)
    assert t.observe("m", False, 20.0) == ("left", 10.0)
    assert t.observe("m", True, 100.0) is None     # 1回だけの検出では復帰しない
    assert t.observe("m", False, 110.0) is None    # 途中で見えなくなれば仕切り直し
    assert t.observe("m", True, 120.0) is None
    assert t.observe("m", True, 130.0) == ("returned", 10.0)   # 2回連続で復帰確定

def test_tracker_seed_restores_state():
    t = PresenceTracker(return_confirm_scans=1)
    t.seed("m", present=False, left_at=500.0)      # 再起動前に退出していた状態
    assert t.observe("m", False, 600.0) is None
    assert t.observe("m", True, 4100.0) == ("returned", 500.0)

def test_store_persistence_across_instances(tmp_path):
    db = tmp_path / "presence.db"
    s1 = PresenceStore(db)
    d = s1.add_device("aa:bb:cc:dd:ee:ff", "Nojima")
    s1.set_state("aa:bb:cc:dd:ee:ff", False, 1234.5, 1200.0)
    s2 = PresenceStore(db)   # コンテナ再起動を模す: 別インスタンスで開き直す
    devices = s2.list_devices()
    assert devices[0]["mac"] == "aa:bb:cc:dd:ee:ff" and devices[0]["name"] == "Nojima"
    state = s2.get_state("aa:bb:cc:dd:ee:ff")
    assert state["present"] == 0 and state["left_at"] == 1234.5   # 退出時刻も保持される
    assert s2.delete_device(d["id"]) is True
    assert s2.list_devices() == []
    assert s2.delete_device(9999) is False

def test_arp_frame_build_and_parse():
    src_mac = bytes.fromhex("001122334455")
    frame = build_arp_request(src_mac, "192.168.1.50", "192.168.1.7")
    # リクエストは opcode=1 なので parse 対象外
    assert parse_arp_frame(frame) is None
    # Reply を組み立てて parse できること
    reply = bytearray(frame)
    reply[21] = 2  # opcode low byte -> reply (frame[20:22] の下位)
    reply[22:28] = bytes.fromhex("aabbccddeeff")       # 送信元MAC
    reply[28:32] = bytes([192, 168, 1, 7])             # 送信元IP
    parsed = parse_arp_frame(bytes(reply))
    assert parsed == ("192.168.1.7", "aa:bb:cc:dd:ee:ff")
    assert parse_arp_frame(b"\x00" * 10) is None

def test_icmp_checksum_known_value():
    # RFC 1071 の例に近い既知データで検証 (全ゼロヘッダは 0xFFFF)
    assert _icmp_checksum(b"\x00" * 8) == 0xFFFF
    data = bytes.fromhex("08000000 00010001".replace(" ", ""))
    assert _icmp_checksum(data) != 0

def test_tracker_forget_resets_to_baseline():
    t = PresenceTracker(leave_aging_sec=10, return_confirm_scans=1)
    t.observe("m", True, 0.0)
    t.observe("m", False, 10.0)
    assert t.observe("m", False, 20.0) == ("left", 10.0)
    t.forget("m")                                   # デバイス削除
    assert t.observe("m", True, 30.0) is None       # 再登録後は初回観測として無言
    assert t.current("m") == (True, None)

def test_tracker_current_unknown_is_none():
    t = PresenceTracker()
    assert t.current("unknown") is None

def test_store_duplicate_raises_value_error(tmp_path):
    import pytest as _pytest
    s = PresenceStore(tmp_path / "dup.db")
    s.add_device("aa:bb:cc:dd:ee:ff", "A")
    with _pytest.raises(ValueError):
        s.add_device("aa:bb:cc:dd:ee:ff", "B")

# ---------- 監視ループ統合 (セルフレビュー修正の回帰テストを含む) ----------

def _run_loop_until(monitor, cond, timeout_s=3.0):
    import asyncio as _aio, time as _t
    async def run():
        task = _aio.create_task(monitor.run())
        try:
            start = _t.monotonic()
            while _t.monotonic() - start < timeout_s:
                if cond():
                    break
                await _aio.sleep(0.02)
        finally:
            task.cancel()
    _aio.run(run())

def test_monitor_loop_detects_left_and_returned(monkeypatch, tmp_path, make_runtime):
    store = PresenceStore(tmp_path / "loop.db")
    store.add_device("aa:bb:cc:dd:ee:10", "タロウ")
    tracker = PresenceTracker(leave_aging_sec=0.025, return_confirm_scans=1)
    scans = [{"aa:bb:cc:dd:ee:10"}, set(), set(), set(), {"aa:bb:cc:dd:ee:10"}]
    idx = {"i": 0}
    def fake_scan(subnet=None):
        s = scans[min(idx["i"], len(scans) - 1)]
        idx["i"] += 1
        return set(s)
    announced = []
    async def fake_announce(name, kind, absence):
        announced.append((name, kind, absence))
    from app.config import Settings
    from app.services.presence import monitor as presence_mod
    monkeypatch.setattr(presence_mod, "scan_present_macs", fake_scan)
    monitor = PresenceMonitor(make_runtime(
        settings=Settings(presence_scan_interval_sec=0.02),
        presence_store=store, presence_tracker=tracker))
    monitor.announce_presence = fake_announce
    _run_loop_until(monitor, lambda: len(announced) >= 2)
    assert [k for _, k, _ in announced] == ["left", "returned"]
    assert announced[0][0] == "タロウ"
    assert announced[1][2] is not None and announced[1][2] >= 0   # 外出時間が算出される
    assert store.list_devices()[0]["present"] == 1                # 最終状態が永続化される (SQLiteは 0/1)

def test_monitor_loop_persists_absent_baseline(monkeypatch, tmp_path, make_runtime):
    # 初回観測が「不在」のデバイスも状態を永続化する (再起動で外出時間の起点が消えない)
    store = PresenceStore(tmp_path / "base.db")
    store.add_device("aa:bb:cc:dd:ee:11", "ジロウ")
    from app.config import Settings
    from app.services.presence import monitor as presence_mod
    monkeypatch.setattr(presence_mod, "scan_present_macs", lambda subnet=None: set())
    monitor = PresenceMonitor(make_runtime(
        settings=Settings(presence_scan_interval_sec=0.02), presence_store=store))
    _run_loop_until(monitor, lambda: store.get_state("aa:bb:cc:dd:ee:11") is not None)
    st = store.get_state("aa:bb:cc:dd:ee:11")
    assert st is not None and not st["present"] and st["left_at"] is not None

def test_announce_presence_retries_then_enqueues(monkeypatch, make_runtime):
    import asyncio as _aio
    from types import SimpleNamespace
    calls = {"n": 0}
    submitted = []
    async def flaky(self, name, style):
        calls["n"] += 1
        if calls["n"] < 3:
            raise RuntimeError("down")
        return SimpleNamespace(style_id=3, name="ずんだもん", style_name="ノーマル")
    class FakeQueue:
        def submit(self, job):
            submitted.append(job)
            return 0
    async def no_sleep(sec):
        pass
    monkeypatch.setattr(SpeakerService, "resolve_auto_speaker", flaky)
    monitor = PresenceMonitor(make_runtime(queue=FakeQueue()))
    monkeypatch.setattr(_aio, "sleep", no_sleep)
    _aio.run(monitor.announce_presence("タロウ", "left", None))
    assert calls["n"] == 3 and len(submitted) == 1
    assert submitted[0].preset_text == "タロウさん、いってらっしゃいなのだ"

def test_announce_presence_returned_text_includes_duration(monkeypatch, make_runtime):
    import asyncio as _aio
    from types import SimpleNamespace
    submitted = []
    async def ok_resolve(self, name, style):
        return SimpleNamespace(style_id=3, name="ずんだもん", style_name="ノーマル")
    class FakeQueue:
        def submit(self, job):
            submitted.append(job)
            return 0
    monkeypatch.setattr(SpeakerService, "resolve_auto_speaker", ok_resolve)
    monitor = PresenceMonitor(make_runtime(queue=FakeQueue()))
    _aio.run(monitor.announce_presence("タロウ", "returned", 3661))
    assert submitted[0].preset_text == "タロウさん、おかえりなのだ。外出時間は1時間1分だったのだ"

def test_announce_presence_gives_up_without_raising(monkeypatch, make_runtime):
    import asyncio as _aio
    calls = {"n": 0}
    submitted = []
    async def always_fail(self, name, style):
        calls["n"] += 1
        raise RuntimeError("down")
    class FakeQueue:
        def submit(self, job):
            submitted.append(job)
            return 0
    async def no_sleep(sec):
        pass
    monkeypatch.setattr(SpeakerService, "resolve_auto_speaker", always_fail)
    monitor = PresenceMonitor(make_runtime(queue=FakeQueue()))
    monkeypatch.setattr(_aio, "sleep", no_sleep)
    _aio.run(monitor.announce_presence("タロウ", "left", None))   # 例外で落ちないこと
    assert calls["n"] == 3 and submitted == []

def test_delete_device_forgets_tracker(client):
    mac = "aa:bb:cc:dd:ee:12"
    r = client.post("/api/v1/devices", json={"mac": mac, "name": "サブロウ"})
    assert r.status_code == 201
    client.app.state.runtime.presence_tracker.observe(mac, True, 1000.0)
    assert client.app.state.runtime.presence_tracker.is_known(mac)
    r = client.delete(f"/api/v1/devices/{r.json()['id']}")
    assert r.status_code == 204
    assert not client.app.state.runtime.presence_tracker.is_known(mac)   # 再登録時に古い状態を持ち越さない

def test_arp_scan_sends_via_sendto_and_collects_reply(monkeypatch):
    import socket as _socket, struct
    from app.services.presence import scan as presence
    eth = bytes.fromhex("aaaaaaaaaaaa") + bytes.fromhex("bbbbbbbbbbbb") + struct.pack("!H", 0x0806)
    arp = (struct.pack("!HHBBH", 1, 0x0800, 6, 4, 2) + bytes.fromhex("bbbbbbbbbbbb")
           + _socket.inet_aton("192.168.1.99") + bytes.fromhex("aaaaaaaaaaaa")
           + _socket.inet_aton("192.168.1.50"))
    reply = eth + arp
    sent = []
    class FakeSock:
        def __init__(self, *a, **k):
            self.n = 0
        def bind(self, addr):
            pass
        def settimeout(self, t):
            pass
        def sendto(self, data, addr):
            sent.append((data, addr))
        def recv(self, buf):
            self.n += 1
            if self.n == 1:
                return reply
            raise _socket.timeout()
        def close(self):
            pass
    monkeypatch.setattr(presence.socket, "socket", FakeSock)
    found = presence._arp_scan_sync("eth0", "192.168.1.50",
                                    bytes.fromhex("aaaaaaaaaaaa"), ["192.168.1.99"], timeout=0.3)
    assert found == {"192.168.1.99": "bb:bb:bb:bb:bb:bb"}
    assert len(sent) == 2 and sent[0][1] == ("eth0", 0)   # 2パス送信し、sendto で宛先を明示している

def test_arp_scan_tolerates_send_errors(monkeypatch):
    import socket as _socket
    from app.services.presence import scan as presence
    class FlakySock:
        def __init__(self, *a, **k): pass
        def bind(self, addr): pass
        def settimeout(self, t): pass
        def sendto(self, data, addr): raise OSError("No buffer space available")
        def recv(self, buf): raise _socket.timeout()
        def close(self): pass
    monkeypatch.setattr(presence.socket, "socket", FlakySock)
    # 全送信が失敗しても例外にならず、空の結果を返す (監視ループを止めない)
    assert presence._arp_scan_sync("eth0", "192.168.1.50", b"\xaa" * 6,
                                   ["192.168.1.1", "192.168.1.2"], timeout=0.2) == {}

def test_scan_falls_back_to_arp_table_when_raw_sockets_denied(monkeypatch):
    from app.services.presence import scan as presence
    monkeypatch.setattr(presence, "detect_lan", lambda: ("wlan0", "192.168.1.50", "aa:aa:aa:aa:aa:aa", 24))
    def deny(*a, **k): raise PermissionError("Operation not permitted")
    monkeypatch.setattr(presence, "_arp_scan_tool_sync", deny)
    monkeypatch.setattr(presence, "_arp_scan_sync", deny)
    monkeypatch.setattr(presence, "_ping_sweep_sync", deny)
    monkeypatch.setattr(presence, "_read_arp_table",
                        lambda: {"192.168.1.99": "bb:bb:bb:bb:bb:bb", "10.0.0.5": "cc:cc:cc:cc:cc:cc"})
    # サブネット内のエントリだけが採用され、例外にならない
    assert presence.scan_present_macs() == {"bb:bb:bb:bb:bb:bb"}

ARP_SCAN_SAMPLE = """Interface: wlo1, type: EN10MB, MAC: 6c:4c:bc:18:ba:0d, IPv4: 192.168.0.50
Starting arp-scan 1.10.0 with 256 hosts (https://github.com/royhills/arp-scan)
192.168.0.1\t6c:4c:bc:18:ba:0d\t(Unknown)
192.168.0.15\t4e:e5:7b:e1:28:1e\t(Unknown: locally administered)
192.168.0.15\t4e:e5:7b:e1:28:1e\t(Unknown: locally administered) (DUP: 2)

3 packets received by filter, 0 packets dropped by kernel
Ending arp-scan 1.10.0: 256 hosts scanned in 2.318 seconds (110.44 hosts/sec). 3 responded
"""

def test_parse_arp_scan_output():
    from app.services.presence.scan import parse_arp_scan_output
    assert parse_arp_scan_output(ARP_SCAN_SAMPLE) == {
        "192.168.0.1": "6c:4c:bc:18:ba:0d",
        "192.168.0.15": "4e:e5:7b:e1:28:1e",
    }
    assert parse_arp_scan_output("") == {}

def test_scan_uses_arp_scan_tool(monkeypatch):
    from app.services.presence import scan as presence
    monkeypatch.setattr(presence, "detect_lan", lambda: ("wlo1", "192.168.0.50", "aa:aa:aa:aa:aa:aa", 24))
    monkeypatch.setattr(presence, "_arp_scan_tool_sync",
                        lambda iface, network: {"192.168.0.15": "4e:e5:7b:e1:28:1e"})
    monkeypatch.setattr(presence, "_read_arp_table", lambda: {})
    assert presence.scan_present_macs() == {"4e:e5:7b:e1:28:1e"}

def test_scan_falls_back_to_python_when_tool_unavailable(monkeypatch):
    from app.services.presence import scan as presence
    def missing(iface, network): raise FileNotFoundError("arp-scan not found")
    monkeypatch.setattr(presence, "detect_lan", lambda: ("wlo1", "192.168.0.50", "aa:aa:aa:aa:aa:aa", 24))
    monkeypatch.setattr(presence, "_arp_scan_tool_sync", missing)
    monkeypatch.setattr(presence, "_arp_scan_sync",
                        lambda *a, **k: {"192.168.0.20": "5e:f5:36:80:97:0e"})
    monkeypatch.setattr(presence, "_read_arp_table", lambda: {})
    assert presence.scan_present_macs() == {"5e:f5:36:80:97:0e"}

def test_default_iface_picks_lowest_metric():
    from app.services.presence.scan import _default_iface
    route = ("Iface\tDestination\tGateway\tFlags\tRefCnt\tUse\tMetric\tMask\n"
             "eth0\t00000000\t0101A8C0\t0003\t0\t0\t600\t00000000\n"
             "wlan0\t00000000\t0101A8C0\t0003\t0\t0\t100\t00000000\n"
             "wlan0\t0001A8C0\t00000000\t0001\t0\t0\t0\t00FFFFFF\n")
    assert _default_iface(route) == "wlan0"
    assert _default_iface("Iface\tDestination\n") is None

def test_format_absence_years():
    assert format_absence(31536000) == "約1年"          # 365日
    assert format_absence(34560000) == "約1年と1か月"    # 400日
    assert format_absence(63072000) == "約2年"          # 730日
    assert format_absence(31449600) == "364日"          # 364日は年表記にしない

def test_put_device_name(client):
    r = client.post("/api/v1/devices", json={"mac": "aa:bb:cc:dd:ee:20", "name": "旧名"})
    assert r.status_code == 201
    did = r.json()["id"]
    try:
        r = client.put(f"/api/v1/devices/{did}", json={"name": " 新しい名前 "})
        assert r.status_code == 200 and r.json()["name"] == "新しい名前"   # 前後の空白は除去される
        r = client.get(f"/api/v1/devices/{did}")                          # 単体GETでも確認できる
        assert r.status_code == 200 and r.json()["name"] == "新しい名前"
    finally:
        client.delete(f"/api/v1/devices/{did}")

def test_put_device_with_same_mac_ok_and_different_mac_rejected(client):
    r = client.post("/api/v1/devices", json={"mac": "aa:bb:cc:dd:ee:22", "name": "MAC検証"})
    did = r.json()["id"]
    try:
        r = client.put(f"/api/v1/devices/{did}", json={"name": "同MAC", "mac": "AA-BB-CC-DD-EE-22"})
        assert r.status_code == 200                                       # 同一MAC (表記違い) は可
        r = client.put(f"/api/v1/devices/{did}", json={"name": "別MAC", "mac": "aa:bb:cc:dd:ee:99"})
        assert r.status_code == 400                                       # MACは変更不可
        r = client.put(f"/api/v1/devices/{did}", json={"name": "不正MAC", "mac": "xyz"})
        assert r.status_code == 400
    finally:
        client.delete(f"/api/v1/devices/{did}")

def test_put_device_not_found_and_patch_removed(client):
    assert client.put("/api/v1/devices/999999", json={"name": "x"}).status_code == 404
    assert client.get("/api/v1/devices/999999").status_code == 404
    r = client.post("/api/v1/devices", json={"mac": "aa:bb:cc:dd:ee:23", "name": "メソッド確認"})
    did = r.json()["id"]
    try:
        assert client.patch(f"/api/v1/devices/{did}", json={"name": "x"}).status_code == 405  # PATCHは廃止
    finally:
        client.delete(f"/api/v1/devices/{did}")

def test_put_device_name_validation(client):
    r = client.post("/api/v1/devices", json={"mac": "aa:bb:cc:dd:ee:21", "name": "検証用"})
    did = r.json()["id"]
    try:
        assert client.put(f"/api/v1/devices/{did}", json={"name": "   "}).status_code == 400
        assert client.put(f"/api/v1/devices/{did}", json={"name": "あ" * 51}).status_code == 400
        assert client.put(f"/api/v1/devices/{did}", json={"name": "あ" * 50}).status_code == 200
    finally:
        client.delete(f"/api/v1/devices/{did}")

def test_store_list_events_order_limit_filter(tmp_path):
    store = PresenceStore(tmp_path / "ev.db")
    store.record_event("aa:bb:cc:dd:ee:01", "父", "left", 1000.0, None)
    store.record_event("aa:bb:cc:dd:ee:01", "父", "returned", 2000.0, 1000.0)
    store.record_event("aa:bb:cc:dd:ee:02", "母", "left", 3000.0, None)
    ev = store.list_events()
    assert [e["kind"] for e in ev] == ["left", "returned", "left"]      # 新しい順
    assert [e["kind"] for e in store.list_events(limit=1)] == ["left"]   # limit
    assert [e["at"] for e in store.list_events(mac="aa:bb:cc:dd:ee:01")] == [2000.0, 1000.0]

def test_announce_presence_neutral_text_for_other_speaker(monkeypatch, make_runtime):
    import asyncio as _aio
    from types import SimpleNamespace
    submitted = []
    async def metan(self, name, style):
        return SimpleNamespace(style_id=2, name="四国めたん", style_name="ノーマル")
    class FakeQueue:
        def submit(self, job):
            submitted.append(job)
            return 0
    monkeypatch.setattr(SpeakerService, "resolve_auto_speaker", metan)
    monitor = PresenceMonitor(make_runtime(queue=FakeQueue()))
    _aio.run(monitor.announce_presence("タロウ", "left", None))
    _aio.run(monitor.announce_presence("タロウ", "returned", 3661))
    # ずんだもん以外が「なのだ」を喋らない
    assert submitted[0].preset_text == "タロウさん、いってらっしゃい"
    assert submitted[1].preset_text == "タロウさん、おかえりなさい。外出時間は1時間1分でした"

def test_store_owner_status(tmp_path):
    store = PresenceStore(tmp_path / "presence.db")
    assert store.owner_status() == {"owners": 0, "home": 0, "unknown": 0}
    a = store.add_device("aa:bb:cc:dd:ee:41", "オーナーA", is_owner=True)
    b = store.add_device("aa:bb:cc:dd:ee:42", "オーナーB", is_owner=True)   # 複数登録可
    store.add_device("aa:bb:cc:dd:ee:43", "家族", is_owner=False)
    # 登録直後は状態未確認
    assert store.owner_status() == {"owners": 2, "home": 0, "unknown": 2}
    store.set_state(a["mac"], True, None, 1000.0)
    store.set_state(b["mac"], False, 900.0, 800.0)
    assert store.owner_status() == {"owners": 2, "home": 1, "unknown": 0}
    store.set_state(a["mac"], False, 2000.0, 1900.0)
    assert store.owner_status() == {"owners": 2, "home": 0, "unknown": 0}
    # オーナー解除・再設定
    store.update_device(a["id"], "オーナーA", is_owner=False)
    assert store.owner_status() == {"owners": 1, "home": 0, "unknown": 0}
    assert store.get_device(a["id"])["is_owner"] == 0
    assert store.get_device(b["id"])["is_owner"] == 1

def test_store_migrates_old_db_without_is_owner(tmp_path):
    import sqlite3
    db = tmp_path / "presence.db"
    conn = sqlite3.connect(str(db))   # 旧バージョンのスキーマで作成
    conn.executescript("""
        CREATE TABLE devices (id INTEGER PRIMARY KEY AUTOINCREMENT,
            mac TEXT NOT NULL UNIQUE, name TEXT NOT NULL, created_at REAL NOT NULL);
        INSERT INTO devices (mac, name, created_at) VALUES ('aa:bb:cc:dd:ee:44', '旧端末', 0);
    """)
    conn.commit(); conn.close()
    store = PresenceStore(db)
    devices = store.list_devices()
    assert devices[0]["name"] == "旧端末" and devices[0]["is_owner"] == 0   # 既存端末は非オーナー
    store.update_device(devices[0]["id"], "旧端末", is_owner=True)
    assert store.owner_status()["owners"] == 1


def test_store_daily_absence_aggregates_by_jst_date(tmp_path):
    from datetime import datetime, timedelta, timezone
    jst = timezone(timedelta(hours=9))
    store = PresenceStore(tmp_path / "daily.db")
    mac = "aa:bb:cc:dd:ee:01"
    # 2026-12-15 00:30 JST (UTCでは12-14) 帰宅・外出1時間は、日付境界で分割され
    # 12-14に30分・12-15に30分が計上される (日本時間の日付で割る)
    t1 = datetime(2026, 12, 15, 0, 30, tzinfo=jst).timestamp()
    t2 = datetime(2026, 12, 15, 20, 0, tzinfo=jst).timestamp()
    t3 = datetime(2026, 12, 16, 9, 0, tzinfo=jst).timestamp()
    store.record_event(mac, "父", "returned", t1, 3600.0)
    store.record_event(mac, "父", "returned", t2, 7200.0)
    store.record_event(mac, "父", "left", t2 + 60, None)          # 退出は集計対象外
    store.record_event(mac, "父", "returned", t3, None)           # 不明は対象外
    store.record_event("aa:bb:cc:dd:ee:02", "母", "returned", t3, 1800.0)
    rows = store.daily_absence()
    assert rows == [
        {"date": "2026-12-14", "absence_sec": 1800.0, "count": 0, "intervals": [[1410.0, 1440.0]], "devices": [{"mac": "aa:bb:cc:dd:ee:01", "name": "父", "intervals": [[1410.0, 1440.0]]}]},
        {"date": "2026-12-15", "absence_sec": 9000.0, "count": 2, "intervals": [[0.0, 30.0], [1080.0, 1200.0]], "devices": [{"mac": "aa:bb:cc:dd:ee:01", "name": "父", "intervals": [[0.0, 30.0], [1080.0, 1200.0]]}]},
        {"date": "2026-12-16", "absence_sec": 1800.0, "count": 1, "intervals": [[510.0, 540.0]], "devices": [{"mac": "aa:bb:cc:dd:ee:02", "name": "母", "intervals": [[510.0, 540.0]]}]},
    ]
    assert store.daily_absence(mac=mac) == rows[:2]
    since = datetime(2026, 12, 16, tzinfo=jst).timestamp()
    assert store.daily_absence(since=since) == [rows[2]]


def test_store_daily_absence_splits_across_midnight(tmp_path):
    from datetime import datetime, timedelta, timezone
    jst = timezone(timedelta(hours=9))
    store = PresenceStore(tmp_path / "cross.db")
    mac = "aa:bb:cc:dd:ee:01"
    # 12/14 20:00 退出 -> 12/15 08:00 帰宅: 当日4時間・翌日8時間に分割される
    left = datetime(2026, 12, 14, 20, 0, tzinfo=jst)
    ret = datetime(2026, 12, 15, 8, 0, tzinfo=jst)
    store.record_event(mac, "父", "returned", ret.timestamp(), (ret - left).total_seconds())
    assert store.daily_absence() == [
        {"date": "2026-12-14", "absence_sec": 4 * 3600.0, "count": 0, "intervals": [[1200.0, 1440.0]], "devices": [{"mac": "aa:bb:cc:dd:ee:01", "name": "父", "intervals": [[1200.0, 1440.0]]}]},
        {"date": "2026-12-15", "absence_sec": 8 * 3600.0, "count": 1, "intervals": [[0.0, 480.0]], "devices": [{"mac": "aa:bb:cc:dd:ee:01", "name": "父", "intervals": [[0.0, 480.0]]}]},
    ]
    # 期間で切り取る場合も重なる分だけ計上される
    since = datetime(2026, 12, 15, tzinfo=jst).timestamp()
    assert store.daily_absence(since=since) == [
        {"date": "2026-12-15", "absence_sec": 8 * 3600.0, "count": 1, "intervals": [[0.0, 480.0]], "devices": [{"mac": "aa:bb:cc:dd:ee:01", "name": "父", "intervals": [[0.0, 480.0]]}]},
    ]
    until = datetime(2026, 12, 15, tzinfo=jst).timestamp()
    assert store.daily_absence(until=until) == [
        {"date": "2026-12-14", "absence_sec": 4 * 3600.0, "count": 0, "intervals": [[1200.0, 1440.0]], "devices": [{"mac": "aa:bb:cc:dd:ee:01", "name": "父", "intervals": [[1200.0, 1440.0]]}]},
    ]


def test_store_daily_absence_multi_day_trip(tmp_path):
    from datetime import datetime, timedelta, timezone
    jst = timezone(timedelta(hours=9))
    store = PresenceStore(tmp_path / "trip.db")
    mac = "aa:bb:cc:dd:ee:01"
    # 12/14 12:00 退出 -> 12/16 12:00 帰宅: 12時間 / 24時間 / 12時間
    left = datetime(2026, 12, 14, 12, 0, tzinfo=jst)
    ret = datetime(2026, 12, 16, 12, 0, tzinfo=jst)
    store.record_event(mac, "父", "returned", ret.timestamp(), (ret - left).total_seconds())
    assert store.daily_absence() == [
        {"date": "2026-12-14", "absence_sec": 12 * 3600.0, "count": 0, "intervals": [[720.0, 1440.0]], "devices": [{"mac": "aa:bb:cc:dd:ee:01", "name": "父", "intervals": [[720.0, 1440.0]]}]},
        {"date": "2026-12-15", "absence_sec": 24 * 3600.0, "count": 0, "intervals": [[0.0, 1440.0]], "devices": [{"mac": "aa:bb:cc:dd:ee:01", "name": "父", "intervals": [[0.0, 1440.0]]}]},
        {"date": "2026-12-16", "absence_sec": 12 * 3600.0, "count": 1, "intervals": [[0.0, 720.0]], "devices": [{"mac": "aa:bb:cc:dd:ee:01", "name": "父", "intervals": [[0.0, 720.0]]}]},
    ]


def test_store_daily_absence_zero_and_absurd_values(tmp_path):
    from datetime import datetime, timedelta, timezone
    jst = timezone(timedelta(hours=9))
    store = PresenceStore(tmp_path / "edge.db")
    mac = "aa:bb:cc:dd:ee:01"
    t = datetime(2026, 12, 15, 12, 0, tzinfo=jst).timestamp()
    store.record_event(mac, "父", "returned", t, 0.0)            # 0秒でも回数は残る
    store.record_event(mac, "父", "returned", t, 100 * 365 * 86400.0)  # 異常値は約10年に丸める
    rows = store.daily_absence()
    assert rows[-1] == {"date": "2026-12-15", "absence_sec": 12 * 3600.0, "count": 2, "intervals": [[0.0, 720.0]], "devices": [{"mac": "aa:bb:cc:dd:ee:01", "name": "父", "intervals": [[0.0, 720.0]]}]}
    assert sum(r["absence_sec"] for r in rows) == 3660 * 86400.0


def test_daily_absence_return_exactly_at_since_counts(tmp_path):
    from datetime import datetime, timedelta, timezone
    jst = timezone(timedelta(hours=9))
    store = PresenceStore(tmp_path / "p.db")
    base = datetime(2026, 12, 15, 0, 0, tzinfo=jst).timestamp()
    store.record_event("aa:bb:cc:dd:ee:ff", "野島", "returned", base, 3600)  # 帰宅が since と同時刻
    rows = store.daily_absence(None, base, base + 86400)
    assert rows == [{"date": "2026-12-15", "absence_sec": 0, "count": 1, "intervals": [], "devices": []}]


def test_daily_absence_multiple_devices_union_not_double_counted(tmp_path):
    from datetime import datetime, timedelta, timezone
    jst = timezone(timedelta(hours=9))
    store = PresenceStore(tmp_path / "multi.db")
    d = datetime(2026, 12, 15, tzinfo=jst)
    def ev(mac, lh, rh):
        left = d.replace(hour=lh); ret = d.replace(hour=rh)
        store.record_event(mac, "x", "returned", ret.timestamp(), (ret - left).total_seconds())
    ev("aa:bb:cc:dd:ee:01", 8, 19)    # スマホ 8:00-19:00
    ev("aa:bb:cc:dd:ee:02", 8, 19)    # ウォッチも同時刻 (完全重複)
    ev("aa:bb:cc:dd:ee:03", 20, 22)   # タブレット 20:00-22:00
    rows = store.daily_absence()
    assert rows == [{"date": "2026-12-15", "absence_sec": 13 * 3600.0, "count": 3,
                     "intervals": [[480.0, 1140.0], [1200.0, 1320.0]],
                     "devices": [
                         {"mac": "aa:bb:cc:dd:ee:01", "name": "x", "intervals": [[480.0, 1140.0]]},
                         {"mac": "aa:bb:cc:dd:ee:02", "name": "x", "intervals": [[480.0, 1140.0]]},
                         {"mac": "aa:bb:cc:dd:ee:03", "name": "x", "intervals": [[1200.0, 1320.0]]},
                     ]}]
    # 端末で絞ればその端末分だけになる
    assert store.daily_absence(mac="aa:bb:cc:dd:ee:03")[0]["absence_sec"] == 2 * 3600.0


def test_daily_absence_total_keeps_second_precision(tmp_path):
    from datetime import datetime, timedelta, timezone
    jst = timezone(timedelta(hours=9))
    store = PresenceStore(tmp_path / "prec.db")
    ret = datetime(2026, 12, 15, 12, 0, 1, tzinfo=jst)
    store.record_event("aa:bb:cc:dd:ee:01", "x", "returned", ret.timestamp(), 3661.0)
    row = store.daily_absence()[0]
    assert row["absence_sec"] == 3661.0


def test_daily_absence_device_intervals_keep_second_precision(tmp_path):
    # 端末別 intervals を0.1分単位に丸めると、3秒の外出が0秒になってしまう
    from datetime import datetime, timedelta, timezone
    jst = timezone(timedelta(hours=9))
    store = PresenceStore(tmp_path / "devprec.db")
    ret = datetime(2026, 12, 15, 12, 0, 3, tzinfo=jst)
    store.record_event("aa:bb:cc:dd:ee:01", "x", "returned", ret.timestamp(), 3.0)
    row = store.daily_absence()[0]
    (a, b), = row["devices"][0]["intervals"]
    assert abs((b - a) * 60 - 3.0) < 0.01
