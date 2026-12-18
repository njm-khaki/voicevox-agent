"""Gemini API による読み上げ原稿の生成。"""
from __future__ import annotations
import logging
import re

from app.services.errors import AnnounceError

from app.config import settings as _default_settings
from app.prompts import SPEAKABLE_RULES, character_profile
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.runtime import Runtime
from app.schemas import AnnounceRequest, Speaker

log = logging.getLogger("voicevox_agent")

def _trim_at_sentence(text: str, max_chars: int | None = None) -> str:
    """上限を超える場合は文の途中で切らないよう、文末 (。！？) 境界で切る。

    - 上限までの範囲に十分な長さの文があれば、最後の文末で切る
    - 文末が手前すぎる場合は、上限を超えてでも次の文末まで延長する (文の途中で終わらせない)
    - 文末が一切無ければ上限でそのまま切る (最終手段)
    """
    if max_chars is None:
        max_chars = _default_settings.max_text_chars
    if len(text) <= max_chars:
        return text
    cut = text[:max_chars]
    idx = max(cut.rfind("。"), cut.rfind("！"), cut.rfind("？"))
    if idx >= max_chars // 2:
        return cut[: idx + 1]
    m = re.search(r"[。！？]", text[max_chars:])
    return text[: max_chars + m.start() + 1] if m else cut

class GenerationService:
    def __init__(self, runtime: Runtime):
        self.runtime = runtime

    async def run_gemini(self, system: str, user: str, use_search: bool = True) -> str:
        """Gemini API (generateContent) を呼び、生成文だけを取り出す。

        - 認証: .env の GEMINI_API_KEY を x-goog-api-key ヘッダーで送る (URLにキーを載せない)
        - system は system_instruction、user は contents として渡す
        """
        url = f"{self.runtime.settings.gemini_base_url}/v1beta/models/{self.runtime.settings.gemini_model}:generateContent"
        generation_config: dict = {"maxOutputTokens": self.runtime.settings.gemini_max_output_tokens, "temperature": 0.7}
        if self.runtime.settings.gemini_thinking_level:
            # Hydrogen 等の思考系モデル向け。思考も出力予算を消費する点に注意
            generation_config["thinkingConfig"] = {"thinkingLevel": self.runtime.settings.gemini_thinking_level}
        body = {
            "system_instruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": generation_config,
        }
        if use_search:
            # Google 検索グラウンディング: モデルの知識ではなく検索結果に基づいて生成させる
            body["tools"] = [{"google_search": {}}]
        try:
            r = await self.runtime.http.post(url, json=body, headers={"x-goog-api-key": self.runtime.settings.gemini_api_key})
        except Exception as e:
            raise AnnounceError(502, f"Gemini API に接続できません: {e}")
        if r.status_code in (401, 403):
            raise AnnounceError(503, "GEMINI_API_KEY が無効です (.env を確認してください)")
        if r.status_code == 404:
            raise AnnounceError(502, f"モデル {self.runtime.settings.gemini_model} が見つかりません (.env の GEMINI_MODEL を確認してください)")
        if r.is_error:
            raise AnnounceError(502, f"Gemini API でエラーが発生しました ({r.status_code}): {r.text[:300]}")
        data = r.json()
        if data.get("promptFeedback", {}).get("blockReason"):
            raise AnnounceError(502, f"Gemini API にブロックされました: {data['promptFeedback']['blockReason']}")
        candidates = data.get("candidates") or []
        if not candidates:
            raise AnnounceError(502, "Gemini API が候補を返しませんでした")
        # finishReason を必ず確認する。これを見ないと、トークン上限やセーフティで
        # 途中終了した文章を「完成した原稿」として読み上げてしまう (実機で発生)
        reason = candidates[0].get("finishReason")
        usage = data.get("usageMetadata", {})
        # thoughts (思考トークン) も出力予算を消費する。空応答の切り分けに必須なので必ず記録する
        log.info("gemini finish=%s tokens(prompt=%s thoughts=%s candidates=%s total=%s)",
                 reason, usage.get("promptTokenCount"), usage.get("thoughtsTokenCount"),
                 usage.get("candidatesTokenCount"), usage.get("totalTokenCount"))
        if reason == "MAX_TOKENS":
            raise AnnounceError(502, "Gemini の出力トークン上限に達し、文章が途中で終了しました"
                                     " (.env の GEMINI_MAX_OUTPUT_TOKENS を増やすか、短めの原稿を依頼してください)")
        if reason not in (None, "STOP"):
            raise AnnounceError(502, f"Gemini が生成を途中で停止しました (理由: {reason})")
        parts = candidates[0].get("content", {}).get("parts", [])
        # 切り分け用にパーツの種別を記録する (検索ON時の Hydrogen で text が無い応答が返る事例がある)
        kinds: list[str] = []
        for part in parts:
            if part.get("thought"):
                kinds.append("thought")
            elif "text" in part:
                kinds.append("text")
            elif "functionCall" in part:
                kinds.append("functionCall:" + str(part["functionCall"].get("name", "?")))
            else:
                kinds.append("/".join(part.keys()) or "empty-part")
        log.info("gemini parts=%s", kinds)
        # 思考系モデルは thought パーツ (思考過程) を混ぜて返すことがある。本文ではないので除外する
        text = "".join(part.get("text", "") for part in parts if not part.get("thought")).strip()
        if not text:
            log.warning("gemini empty text; candidate=%s", str(candidates[0])[:1000])
        return text

    async def generate_text(self, req: AnnounceRequest, speaker: Speaker) -> str:
        """ユーザー入力をそのまま投げず、(a)話し方 (b)読み上げルール (c)依頼内容 を分離して渡す。
        こうすることで、依頼文の言い回しが本文に混ざったり、記号類で合成が崩れたりするのを防ぐ。"""
        if not self.runtime.settings.gemini_api_key:
            raise AnnounceError(503, "GEMINI_API_KEY が未設定です (.env を確認してください)")
        system = (
            "あなたは音声読み上げ原稿のライターです。\n"
            f"【読み上げるキャラクター】{speaker.name}（スタイル: {speaker.style_name}）\n"
            f"【話し方】{character_profile(speaker.name)}\n"
            + SPEAKABLE_RULES + "\n"
            f"【長さ】最大 {self.runtime.settings.max_text_chars} 文字"
        )
        if req.extra_instruction: system += f"\n【追加の口調指示】{req.extra_instruction}"
        if not req.prompt:
            raise AnnounceError(500, "内部エラーが発生しました: 生成モードで prompt が未指定です")
        # ユーザー入力は「依頼内容」として明示的に区切って渡す (入力文そのものを読み上げさせない)
        user = (
            "次の【依頼内容】に沿って、キャラクターが読み上げる原稿を作成してください。\n"
            "依頼内容は「何を話すか」の指示であり、その文面自体を原稿に含めないでください。\n"
            f"【依頼内容】\n{req.prompt}"
        )
        text = await self.run_gemini(system, user, use_search=req.use_search is not False)
        if not text: raise AnnounceError(502, "Geminiが空の文章を返しました")
        return _trim_at_sentence(text, self.runtime.settings.max_text_chars)

