"""API の統合テスト (モック VOICEVOX / モック Gemini / ダミー再生)。

実サービス・実スピーカーには接続しない。検証するのは:
- エンドポイントの振る舞いとエラー振り分け
- Gemini へ送るリクエストの形式 (3層プロンプト、認証ヘッダー)
- ステートマシン経由の後始末 (ファイル削除、ゲート解放、final_state)
"""
import asyncio
import httpx
import pytest
from app.config import _parse_speaker_id, settings
from app.schemas import Speaker
from app.services.generation import GenerationService
from app.services.speakers import SpeakerService, pick_random_speaker

ANNOUNCE = "/api/v1/announcements"
BODY = {"prompt": "朝の天気を元気に伝えて", "speaker_id": 3, "speed_scale": 1.0}

def test_health(client):
    r = client.get("/health")
    assert r.status_code == 200
    body = r.json()
    assert body["voicevox"] == "up"
    assert body["gemini_configured"] is True
    assert body["active_jobs"] == []
    assert body["schedule"]["enabled"] is False       # テスト用 env で無効化されている
    assert body["schedule"]["speaker"] == "ランダム"   # 未指定時は毎回ランダム
    assert body["schedule"]["time"] == "07:00"

def test_speakers(client):
    r = client.get("/api/v1/speakers")
    assert r.status_code == 200
    speakers = r.json()
    assert speakers[0]["name"] == "ずんだもん" and speakers[0]["style_id"] == 3

def test_openapi_published(client):
    r = client.get("/openapi.json")
    assert r.status_code == 200
    assert ANNOUNCE in r.json()["paths"]

def wait_announcement(client, announcement_id, timeout=20):
    """アナウンスが終端状態になるまでポーリングする (非同期APIの利用側の作法)。"""
    import time as _t
    start = _t.monotonic()
    while _t.monotonic() - start < timeout:
        body = client.get(f"{ANNOUNCE}/{announcement_id}").json()
        if body["state"] in ("completed", "failed", "rejected"):
            return body
        _t.sleep(0.1)
    raise AssertionError(f"announcement {announcement_id} did not finish in {timeout}s")

def create_and_wait(client, body=None):
    r = client.post(ANNOUNCE, json=body or BODY)
    assert r.status_code == 202
    return wait_announcement(client, r.json()["id"])

def test_announce_success(client, main_mod):
    r = client.post(ANNOUNCE, json=BODY)
    assert r.status_code == 202                                    # 非同期受理
    assert r.headers["location"] == f"{ANNOUNCE}/{r.json()['id']}"  # リソースの URI
    assert r.json()["state"] in ("pending", "generating", "synthesizing", "playing", "cleaning")
    body = wait_announcement(client, r.json()["id"])
    assert body["state"] == "completed"
    assert body["generated_text"] == "おはようなのだ。今日は晴れるのだ。"
    assert body["speaker_name"] == "ずんだもん"
    assert body["source"] == "web" and body["error"] is None
    # 後始末: ファイルが残らず、処理中一覧からも外れる (履歴には残る)
    assert list(settings.audio_tmp_dir.glob("*.wav")) == []
    assert client.app.state.runtime.queue.active_count == 0
    assert client.get("/health").json()["active_jobs"] == []

def test_announcement_completes_without_client_polling(client, main_mod, play_cmd, monkeypatch):
    """タブを閉じたケースの回帰テスト: POST 後にクライアントが一切アクセスしなくても、
    サーバー側ワーカーが再生まで完走する (再生はクライアント接続に依存しない)。"""
    import time as _t
    monkeypatch.setattr(settings, "playback_command", play_cmd["slow"])  # 3秒かかる再生
    r = client.post(ANNOUNCE, json=BODY)
    assert r.status_code == 202
    job_id = r.json()["id"]
    # ここから先は HTTP リクエストを一切しない (= タブを閉じた状態と等価)。
    # 内部レジストリを直接参照するのはテストハーネスの都合であり、API アクセスではない
    job = None
    start = _t.monotonic()
    while _t.monotonic() - start < 20:
        job = client.app.state.runtime.queue.get(job_id)
        if job is not None and job.is_terminal:
            break
        _t.sleep(0.1)
    assert job is not None and job.state.value == "completed"
    assert list(settings.audio_tmp_dir.glob("*.wav")) == []

def test_gemini_request_shape(client):
    create_and_wait(client)
    cap = httpx.get("http://127.0.0.1:50122/__last_gemini__", timeout=5, trust_env=False).json()
    assert cap["model"] == "gemini-3.8-flash"
    assert cap["api_key_header"] == "AIza-test-key"      # キーはヘッダーで送る
    system = cap["body"]["system_instruction"]["parts"][0]["text"]
    assert "ずんだもん" in system and "なのだ" in system  # キャラの話し方
    assert "口語体" in system and "絵文字" in system       # 読み上げルール
    user = cap["body"]["contents"][0]["parts"][0]["text"]
    assert "【依頼内容】" in user and BODY["prompt"] in user  # 入力は区切って渡す
    assert user != BODY["prompt"]                          # そのまま投げていない

def test_gemini_max_tokens_finish_fails_instead_of_truncated_playback(client, main_mod):
    """トークン上限で途中終了した生成文を、完成扱いで読み上げない (実機不具合の回帰)。"""
    body = create_and_wait(client, {**BODY, "prompt": "__finish_max_tokens__ 長い原稿"})
    assert body["state"] == "failed" and body["error"]["status"] == 502
    assert "トークン上限" in body["error"]["detail"]
    assert list(settings.audio_tmp_dir.glob("*.wav")) == []

def test_gemini_safety_finish_fails_instead_of_truncated_playback(client, main_mod):
    """セーフティ停止した生成文も、途中までを読み上げない。"""
    body = create_and_wait(client, {**BODY, "prompt": "__finish_safety__ 事件の原稿"})
    assert body["state"] == "failed" and body["error"]["status"] == 502
    assert "SAFETY" in body["error"]["detail"]

def test_thought_parts_are_excluded_from_text(client):
    """思考系モデルが返す thought パーツ (思考過程) を本文に混ぜない。"""
    body = create_and_wait(client, {**BODY, "prompt": "__thought_parts__ 原稿"})
    assert body["state"] == "completed"
    assert body["generated_text"] == "おはようなのだ。今日は晴れるのだ。"
    assert "構成を考えます" not in body["generated_text"]

def test_announce_playback_failure(client, main_mod, play_cmd, monkeypatch):
    monkeypatch.setattr(settings, "playback_command", play_cmd["ng"])
    body = create_and_wait(client)
    assert body["state"] == "failed" and body["error"]["status"] == 502   # 失敗はリソース表現に残る
    # 失敗時もファイル削除と解放が行われる
    assert list(settings.audio_tmp_dir.glob("*.wav")) == []
    assert client.app.state.runtime.queue.active_count == 0
    # 状態が壊れていないこと (次は成功する)
    monkeypatch.setattr(settings, "playback_command", play_cmd["ok"])
    assert create_and_wait(client)["state"] == "completed"

def test_announce_invalid_speaker(client, main_mod):
    r = client.post(ANNOUNCE, json={**BODY, "speaker_id": 999})
    assert r.status_code == 400   # 生成APIを呼ぶ前に弾く
    assert client.app.state.runtime.queue.active_count == 0

def test_announce_validation_error(client):
    r = client.post(ANNOUNCE, json={"prompt": "", "speaker_id": 3})
    assert r.status_code == 422

def test_announce_timeout(client, main_mod, play_cmd, monkeypatch):
    monkeypatch.setattr(settings, "playback_command", play_cmd["slow"])  # 3秒かかる再生
    monkeypatch.setattr(settings, "job_timeout_sec", 1)                  # ジョブ期限1秒
    body = create_and_wait(client)
    assert body["state"] == "failed" and body["error"]["status"] == 504
    assert list(settings.audio_tmp_dir.glob("*.wav")) == []
    assert client.app.state.runtime.queue.active_count == 0

def test_announce_concurrent_queue(client, main_mod, play_cmd, monkeypatch):
    """同時3件: すべてキューに積まれ、順に処理されて全件成功する (件数制限なし)。
    再生が各3秒のため、直列処理なら合計で約9秒かかることでも順序性を確認する。"""
    import concurrent.futures, time
    monkeypatch.setattr(settings, "playback_command", play_cmd["slow"])
    def post(_):
        r = client.post(ANNOUNCE, json=BODY)
        assert r.status_code == 202          # 受理は即座に返る
        return r.json()["id"]
    t0 = time.monotonic()
    with concurrent.futures.ThreadPoolExecutor(3) as ex:
        ids = list(ex.map(post, range(3)))
    states = [wait_announcement(client, i, timeout=30)["state"] for i in ids]
    elapsed = time.monotonic() - t0
    assert states == ["completed"] * 3
    assert elapsed >= 7   # 並列再生なら約3秒で終わるはずが、キューで直列化され約9秒かかる
    assert client.app.state.runtime.queue.active_count == 0

def _last_gemini():
    return httpx.get("http://127.0.0.1:50122/__last_gemini__", timeout=5, trust_env=False).json()

def test_announce_search_on_by_default(client):
    create_and_wait(client)
    # 既定で Google 検索グラウンディングが有効
    assert _last_gemini()["body"]["tools"] == [{"google_search": {}}]

def test_announce_search_explicitly_off(client):
    assert create_and_wait(client, {**BODY, "use_search": False})["state"] == "completed"
    assert "tools" not in _last_gemini()["body"]   # 明示的に false の場合のみ検索しない

def test_announce_with_search_grounding(client):
    assert create_and_wait(client, {**BODY, "use_search": True})["state"] == "completed"
    assert _last_gemini()["body"]["tools"] == [{"google_search": {}}]

# ---------- デバイス登録 API ----------
DEVICES = "/api/v1/devices"
def _clear_devices(client):
    for d in client.get(DEVICES).json():
        client.delete(f"{DEVICES}/{d['id']}")

def test_devices_crud_and_validation(client):
    _clear_devices(client)
    r = client.post(DEVICES, json={"mac": "AA-BB-CC-DD-EE-FF", "name": "Nojima"})
    assert r.status_code == 201
    device = r.json()
    assert device["mac"] == "aa:bb:cc:dd:ee:ff"   # 正規化されて保存される
    assert device["present"] is None              # 未観測
    # 重複は 409
    assert client.post(DEVICES, json={"mac": "aa:bb:cc:dd:ee:ff", "name": "x"}).status_code == 409
    # 不正な MAC は 400
    assert client.post(DEVICES, json={"mac": "not-a-mac", "name": "x"}).status_code == 400
    # 一覧と削除
    assert len(client.get(DEVICES).json()) == 1
    assert client.delete(f"{DEVICES}/{device['id']}").status_code == 204
    assert client.get(DEVICES).json() == []
    assert client.delete(f"{DEVICES}/99999").status_code == 404

def test_devices_persist_across_restarts(client, main_mod, play_cmd, monkeypatch):
    """コンテナ再起動 (TestClient の作り直し) 後も登録が残ること。"""
    from fastapi.testclient import TestClient
    _clear_devices(client)
    client.post(DEVICES, json={"mac": "11:22:33:44:55:66", "name": "Taro"})
    with TestClient(main_mod.app) as c2:
        devices = c2.get(DEVICES).json()
        assert any(d["mac"] == "11:22:33:44:55:66" and d["name"] == "Taro" for d in devices)
        _clear_devices(c2)


# ---------- announcements リソースの設計 (RESTful 化) ----------
def test_direct_read_aloud_skips_generation(client):
    # 直接読み上げ: 入力文がそのまま読み上げられ、生成文 (モックの固定文) にはならない
    body = create_and_wait(client, {"text": "こんにちは。直接読み上げのテストです。", "speaker_id": 3})
    assert body["state"] == "completed"
    assert body["mode"] == "direct"
    assert body["generated_text"] == "こんにちは。直接読み上げのテストです。"
    assert body["prompt"] == "こんにちは。直接読み上げのテストです。"

def test_direct_read_aloud_long_text_split_synthesis(client):
    # 長文でも分割合成で読み上げられる (モックエンジンは150文字超の単発合成を拒否する)
    text = "これは分割合成の確認です。" * 30   # 390文字
    body = create_and_wait(client, {"text": text, "speaker_id": 3})
    assert body["state"] == "completed" and body["generated_text"] == text

def test_announce_mode_validation(client):
    # prompt と text は排他で、どちらか一方が必須
    assert client.post(ANNOUNCE, json={"prompt": "x", "text": "y"}).status_code == 422
    assert client.post(ANNOUNCE, json={"speaker_id": 3}).status_code == 422
    # 生成専用パラメータは直接読み上げでは指定できない
    assert client.post(ANNOUNCE, json={"text": "y", "extra_instruction": "元気に"}).status_code == 422
    assert client.post(ANNOUNCE, json={"text": "y", "use_search": False}).status_code == 422
    # 空白のみは不可
    assert client.post(ANNOUNCE, json={"text": "   "}).status_code == 422
    assert client.post(ANNOUNCE, json={"prompt": "   "}).status_code == 422
    # 生成モードの表現には mode=generate が入る
    body = create_and_wait(client)
    assert body["mode"] == "generate"

def test_announcement_not_found(client):
    assert client.get(f"{ANNOUNCE}/no-such-id").status_code == 404

def test_announcement_list_includes_recent(client):
    body = create_and_wait(client)
    items = client.get(ANNOUNCE).json()
    assert any(a["id"] == body["id"] and a["state"] == "completed" for a in items)

def test_old_announce_endpoint_removed(client):
    assert client.post("/api/v1/announce", json=BODY).status_code in (404, 405)

def test_presence_events_endpoint(client, main_mod):
    store = client.app.state.runtime.presence_store
    d = client.post("/api/v1/devices", json={"mac": "AA:BB:CC:DD:EE:31", "name": "のじま"}).json()
    store.record_event(d["mac"], "のじま", "left", 1000.0, None)
    store.record_event(d["mac"], "のじま", "returned", 4661.0, 3661.0)
    r = client.get("/api/v1/presence/events")
    assert r.status_code == 200
    ev = r.json()
    assert [e["kind"] for e in ev] == ["returned", "left"]
    assert ev[0]["device_id"] == d["id"] and ev[0]["absence_sec"] == 3661.0
    assert ev[0]["absence_text"] == "1時間1分"          # 読み上げと同じ表記を再利用
    assert ev[1]["absence_text"] is None
    assert ev[0]["at"].endswith("+09:00")
    # 端末で絞り込み / 存在しない端末は 404 / limit 検証
    assert len(client.get("/api/v1/presence/events", params={"device_id": d["id"]}).json()) == 2
    assert client.get("/api/v1/presence/events", params={"device_id": 99999}).status_code == 404
    assert client.get("/api/v1/presence/events", params={"limit": 0}).status_code == 422
    # 端末を削除しても履歴は残り、device_id は null になる (氏名は当時のまま)
    client.delete(f"/api/v1/devices/{d['id']}")
    ev = client.get("/api/v1/presence/events").json()
    assert len(ev) == 2 and ev[0]["device_id"] is None and ev[0]["name"] == "のじま"

def test_presence_events_period_filter(client, main_mod):
    from datetime import datetime, timedelta, timezone
    jst = timezone(timedelta(hours=9))
    def epoch(y, mo, d, h=0):
        return datetime(y, mo, d, h, tzinfo=jst).timestamp()
    store = client.app.state.runtime.presence_store
    d = client.post("/api/v1/devices", json={"mac": "AA:BB:CC:DD:EE:32", "name": "のじま"}).json()
    store.record_event(d["mac"], "のじま", "left", epoch(2026, 12, 10, 8), None)
    store.record_event(d["mac"], "のじま", "returned", epoch(2026, 12, 11, 19), 126000.0)
    store.record_event(d["mac"], "のじま", "left", epoch(2026, 12, 12, 7), None)
    url = "/api/v1/presence/events"
    # since のみ / until のみ / 両方 (半開区間: since 以上・until 未満)
    ev = client.get(url, params={"device_id": d["id"], "since": "2026-12-11T00:00:00+09:00"}).json()
    assert [e["kind"] for e in ev] == ["left", "returned"]
    ev = client.get(url, params={"device_id": d["id"], "until": "2026-12-12T00:00:00+09:00"}).json()
    assert [e["kind"] for e in ev] == ["returned", "left"]
    ev = client.get(url, params={"device_id": d["id"], "since": "2026-12-11T00:00:00+09:00",
                                 "until": "2026-12-12T00:00:00+09:00"}).json()
    assert len(ev) == 1 and ev[0]["kind"] == "returned"
    # 境界: since と同時刻は含み、until と同時刻は含まない
    ev = client.get(url, params={"device_id": d["id"], "since": "2026-12-11T19:00:00+09:00"}).json()
    assert len(ev) == 2
    ev = client.get(url, params={"device_id": d["id"], "until": "2026-12-11T19:00:00+09:00"}).json()
    assert len(ev) == 1
    # タイムゾーン未指定は日本時間として扱う
    ev = client.get(url, params={"device_id": d["id"], "since": "2026-12-11T00:00:00"}).json()
    assert len(ev) == 2
    # 端末フィルタとの併用
    ev = client.get(url, params={"device_id": d["id"],
                                 "since": "2026-12-12T00:00:00+09:00"}).json()
    assert len(ev) == 1
    # 不正な期間・形式
    assert client.get(url, params={"device_id": d["id"], "since": "2026-12-12T00:00:00+09:00",
                                   "until": "2026-12-11T00:00:00+09:00"}).status_code == 400
    assert client.get(url, params={"device_id": d["id"], "since": "2026-12-11T00:00:00+09:00",
                                   "until": "2026-12-11T00:00:00+09:00"}).status_code == 400
    assert client.get(url, params={"device_id": d["id"], "since": "not-a-date"}).status_code == 422

def test_presence_events_paging(client, main_mod):
    store = client.app.state.runtime.presence_store
    d = client.post("/api/v1/devices", json={"mac": "AA:BB:CC:DD:EE:33", "name": "のじま"}).json()
    for i in range(5):
        store.record_event(d["mac"], "のじま", "left" if i % 2 == 0 else "returned",
                           1_700_000_000.0 + i * 3600, None)
    url = "/api/v1/presence/events"
    # limit/offset でページングでき、総件数は X-Total-Count で返る
    r = client.get(url, params={"device_id": d["id"], "limit": 2, "offset": 0})
    assert r.headers["X-Total-Count"] == "5"
    assert [e["at"] for e in r.json()] == sorted([e["at"] for e in r.json()], reverse=True)
    page1 = [e["id"] for e in r.json()]
    page2 = [e["id"] for e in client.get(url, params={"device_id": d["id"], "limit": 2, "offset": 2}).json()]
    page3 = [e["id"] for e in client.get(url, params={"device_id": d["id"], "limit": 2, "offset": 4}).json()]
    assert len(page1) == 2 and len(page2) == 2 and len(page3) == 1
    assert len(set(page1 + page2 + page3)) == 5          # ページ間で重複・欠落がない
    # 範囲外の offset は空リスト (総件数は変わらない)
    r = client.get(url, params={"device_id": d["id"], "limit": 2, "offset": 100})
    assert r.json() == [] and r.headers["X-Total-Count"] == "5"
    # offset の検証 (負数・過大な値は 422。SQLite の整数範囲を超える値で500にしない)
    assert client.get(url, params={"offset": -1}).status_code == 422
    assert client.get(url, params={"offset": 10**30}).status_code == 422
    # 期間フィルタでも総件数は絞り込み後の件数になる
    # (種データは 2023-11-15 07:13〜11:13 JST の5件)
    r = client.get(url, params={"device_id": d["id"], "limit": 2,
                                "since": "2023-11-15T00:00:00+09:00",
                                "until": "2023-11-16T00:00:00+09:00"})
    assert len(r.json()) == 2 and r.headers["X-Total-Count"] == "5"
    r = client.get(url, params={"device_id": d["id"],
                                "since": "2023-11-16T00:00:00+09:00"})
    assert r.json() == [] and r.headers["X-Total-Count"] == "0"
    # 極端な日付でもエラーにならない
    assert client.get(url, params={"since": "0001-01-01T00:00:00+09:00"}).status_code == 200

def test_device_owner_flag(client):
    d = client.post("/api/v1/devices", json={"mac": "AA:BB:CC:DD:EE:51", "name": "オーナー",
                                             "is_owner": True}).json()
    assert d["is_owner"] is True
    d2 = client.post("/api/v1/devices", json={"mac": "AA:BB:CC:DD:EE:52", "name": "家族"}).json()
    assert d2["is_owner"] is False          # 既定は非オーナー
    # PUT は表現全体の置き換え: is_owner 省略で false になる
    r = client.put(f"/api/v1/devices/{d['id']}", json={"name": "オーナー改名"})
    assert r.json()["is_owner"] is False
    r = client.put(f"/api/v1/devices/{d['id']}", json={"name": "オーナー改名", "is_owner": True})
    assert r.json()["is_owner"] is True
    # health にオーナーゲート状態が含まれる
    gate = client.get("/health").json()["schedule"]["owner_gate"]
    assert gate["owners"] >= 1
    assert gate["presence_enabled"] is False and gate["will_run"] is True

def test_pick_random_speaker_prefers_normal_style():
    import random as _random
    S = Speaker
    speakers = [
        S(name="ずんだもん", speaker_uuid="u1", style_id=1, style_name="あまあま"),
        S(name="ずんだもん", speaker_uuid="u1", style_id=3, style_name="ノーマル"),
        S(name="四国めたん", speaker_uuid="u2", style_id=2, style_name="ノーマル"),
    ]
    rng = _random.Random(42)
    picks = [pick_random_speaker(speakers, rng) for _ in range(100)]
    assert {p.style_id for p in picks} == {3, 2}        # あまあま (id=1) は候補に入らない
    assert {p.name for p in picks} == {"ずんだもん", "四国めたん"}

def test_resolve_auto_speaker_pinned_or_random(monkeypatch, make_runtime):
    import asyncio as _aio
    from types import SimpleNamespace
    async def pinned(self, name, style):
        return SimpleNamespace(name=f"pinned:{name}")
    async def random_pick(self):
        return SimpleNamespace(name="random")
    monkeypatch.setattr(SpeakerService, "resolve_speaker_by_name", pinned)
    monkeypatch.setattr(SpeakerService, "resolve_random_speaker", random_pick)
    service = SpeakerService(make_runtime())
    assert _aio.run(service.resolve_auto_speaker("ずんだもん", "ノーマル")).name == "pinned:ずんだもん"
    assert _aio.run(service.resolve_auto_speaker("", "ノーマル")).name == "random"

def test_parse_speaker_id():
    assert _parse_speaker_id("") is None
    assert _parse_speaker_id(None) is None
    assert _parse_speaker_id("3") == 3
    assert _parse_speaker_id("abc") is None

def test_announce_without_speaker_id_uses_random(client, main_mod, monkeypatch):
    async def fake_random(self):
        return Speaker(name="四国めたん", speaker_uuid="u2", style_id=2, style_name="ノーマル")
    monkeypatch.setattr(SpeakerService, "resolve_random_speaker", fake_random)
    body = create_and_wait(client, {"prompt": "テストなのだ", "speed_scale": 1.0, "use_search": False})
    assert body["state"] == "completed"
    assert body["speaker_id"] == 2 and body["speaker_name"] == "四国めたん"  # 解決済み ID に正規化される

def test_announce_without_speaker_id_uses_env_default(client, main_mod, monkeypatch):
    async def must_not_call(self):
        raise AssertionError("DEFAULT_SPEAKER_ID があるのにランダム抽選した")
    monkeypatch.setattr(SpeakerService, "resolve_random_speaker", must_not_call)
    monkeypatch.setattr(settings, "default_speaker_id", 3)
    body = create_and_wait(client, {"prompt": "テストなのだ", "speed_scale": 1.0, "use_search": False})
    assert body["state"] == "completed" and body["speaker_id"] == 3

def test_announce_long_text_synthesized_in_chunks(client, main_mod, monkeypatch):
    # モック VOICEVOX は 150 字超の audio_query を 500 にする (実エンジンの長文失敗を模擬)。
    # 生成文が 286 字でも、文境界で分割して合成すれば完了できることを確認する。
    long_text = "今日はとても良い天気なのだ。" * 22   # 13字 × 22 = 286 字
    async def fake_generate(self, req, speaker):
        return long_text
    monkeypatch.setattr(GenerationService, "generate_text", fake_generate)
    httpx.post("http://127.0.0.1:50121/__reset_audio_queries__", timeout=5, trust_env=False)  # audio_query の記録は VOICEVOX 側プロセス (50121) にある
    body = create_and_wait(client, {"prompt": "長い話をして", "speaker_id": 3, "speed_scale": 1.0, "use_search": False})
    assert body["state"] == "completed"
    queries = httpx.get("http://127.0.0.1:50121/__audio_queries__", timeout=5, trust_env=False).json()
    assert len(queries) >= 3                                  # 複数回に分けて合成した
    assert all(len(q) <= 100 for q in queries)                # 1回あたりは上限以下
    assert "".join(queries) == long_text                      # 全文が欠けずに合成された
    assert list(settings.audio_tmp_dir.glob("*.wav")) == []   # 断片・連結後とも残らない

def test_announce_text_over_300_chars_not_truncated(client, main_mod, monkeypatch):
    # 旧上限 (300字) を超える生成文でも、新上限 (1000字) 以内なら切り捨てず全文を読み上げる
    long_text = "今日はとても良い天気なのだ。" * 52   # 13字 × 52 = 676 字
    async def fake_run_gemini(self, system, user, use_search=True):
        return long_text
    monkeypatch.setattr(GenerationService, "run_gemini", fake_run_gemini)
    httpx.post("http://127.0.0.1:50121/__reset_audio_queries__", timeout=5, trust_env=False)
    body = create_and_wait(client, {"prompt": "長い話をして", "speaker_id": 3, "speed_scale": 1.0, "use_search": False})
    assert body["state"] == "completed"
    assert body["generated_text"] == long_text          # 途中で切り捨てられていない
    queries = httpx.get("http://127.0.0.1:50121/__audio_queries__", timeout=5, trust_env=False).json()
    assert "".join(queries) == long_text                # 合成にも全文が渡っている

def test_mock_engine_rejects_single_long_query():
    # 前提の確認: 分割しなければ (286字を1回で投げれば) モックエンジンは失敗させる
    r = httpx.post("http://127.0.0.1:50121/audio_query", params={"text": "あ" * 200, "speaker": 3},
                   timeout=5, trust_env=False)
    assert r.status_code == 500

def test_announce_empty_generated_text_fails_cleanly(client, main_mod, monkeypatch):
    async def empty_generate(self, req, speaker):
        return ""
    monkeypatch.setattr(GenerationService, "generate_text", empty_generate)
    body = create_and_wait(client, {"prompt": "テスト", "speaker_id": 3, "speed_scale": 1.0, "use_search": False})
    assert body["state"] == "failed" and body["error"]["status"] == 502
    assert list(settings.audio_tmp_dir.glob("*.wav")) == []


def test_daily_absence_endpoint(client, main_mod):
    from datetime import datetime, timedelta, timezone
    jst = timezone(timedelta(hours=9))
    d = client.app.state.runtime.presence_store.add_device("aa:bb:cc:dd:ee:77", "のじま")
    t = datetime(2026, 12, 15, 19, 0, tzinfo=jst).timestamp()
    client.app.state.runtime.presence_store.record_event(d["mac"], "のじま", "returned", t, 8 * 3600.0)
    r = client.get("/api/v1/presence/absence/daily", params={"device_id": d["id"]})
    assert r.status_code == 200
    assert r.json() == [{"date": "2026-12-15", "absence_sec": 28800.0, "count": 1, "intervals": [[660.0, 1140.0]], "devices": [{"mac": "aa:bb:cc:dd:ee:77", "name": "のじま", "intervals": [[660.0, 1140.0]]}]}]
    assert client.get("/api/v1/presence/absence/daily",
                      params={"device_id": 99999}).status_code == 404
    assert client.get("/api/v1/presence/absence/daily",
                      params={"since": "2026-12-16", "until": "2026-12-15"}).status_code == 400
