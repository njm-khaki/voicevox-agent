"""テスト用のモックサーバー (VOICEVOX Engine + Gemini API)。

実サービスには接続せず、リクエスト形式とレスポンス処理だけを検証する。
conftest が uvicorn サブプロセスとして2ポートで起動する (同じアプリで両方のルートを持つ)。
Gemini への最後のリクエストは GET /__last_gemini__ で取得でき、テストから検証できる。
"""
import json
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import Response

app = FastAPI()
_last_gemini: dict = {}

@app.get("/version")
def version():
    return "0.25.1"

@app.get("/speakers")
def speakers():
    return [
        {"name": "ずんだもん", "speaker_uuid": "uuid-zunda",
         "styles": [{"id": 3, "name": "ノーマル"}, {"id": 1, "name": "あまあま"}]},
        {"name": "四国めたん", "speaker_uuid": "uuid-metan",
         "styles": [{"id": 2, "name": "ノーマル"}]},
    ]

_audio_queries: list[str] = []

@app.post("/audio_query")
def audio_query(text: str, speaker: int):
    if speaker not in (1, 2, 3):
        raise HTTPException(422, "unknown speaker")
    _audio_queries.append(text)
    if len(text) > 150:
        # 実エンジンで長文を1回で合成すると失敗し得ることを模擬する (上限の模擬値)
        raise HTTPException(500, "text too long (simulated engine limit)")
    return {"speedScale": 1.0, "text": text}

@app.get("/__audio_queries__")
def audio_queries():
    return list(_audio_queries)

@app.post("/__reset_audio_queries__")
def reset_audio_queries():
    _audio_queries.clear()
    return {"ok": True}

def _tiny_wav() -> bytes:
    import io, wave as _wave
    buf = io.BytesIO()
    with _wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(24000)
        w.writeframes(b"\x00\x00" * 2400)   # 0.1 秒の無音
    return buf.getvalue()

_TINY_WAV = _tiny_wav()

@app.post("/synthesis")
def synthesis(speaker: int, query: dict):
    return Response(_TINY_WAV, media_type="audio/wav")

@app.post("/v1beta/models/{model}:generateContent")
async def generate_content(model: str, request: Request):
    body = await request.json()
    _last_gemini.clear()
    _last_gemini.update({
        "model": model,
        "api_key_header": request.headers.get("x-goog-api-key"),
        "body": body,
    })
    prompt = body["contents"][0]["parts"][0]["text"]
    if "__finish_max_tokens__" in prompt:
        return {"candidates": [{"finishReason": "MAX_TOKENS",
                                "content": {"parts": [{"text": "長い原稿の途中まで来たところで"}]}}],
                "usageMetadata": {"promptTokenCount": 50, "candidatesTokenCount": 4096, "totalTokenCount": 4146}}
    if "__thought_parts__" in prompt:
        return {"candidates": [{"finishReason": "STOP",
                                "content": {"parts": [
                                    {"thought": True, "text": "まず構成を考えます"},
                                    {"text": "おはようなのだ。今日は晴れるのだ。"}]}}]}
    if "__finish_safety__" in prompt:
        return {"candidates": [{"finishReason": "SAFETY",
                                "content": {"parts": [{"text": "事件についてお伝えします。現場では"}]}}]}
    return {"candidates": [{"finishReason": "STOP",
                            "content": {"parts": [{"text": "おはようなのだ。今日は晴れるのだ。"}]}}]}

@app.get("/__last_gemini__")
def last_gemini():
    return _last_gemini
