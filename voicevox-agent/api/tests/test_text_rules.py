"""文章生成まわりの純粋関数のテスト。"""
from app.prompts import character_profile
from app.services.generation import _trim_at_sentence

def test_trim_keeps_short_text():
    assert _trim_at_sentence("短い文です。") == "短い文です。"

def test_trim_cuts_at_sentence_boundary():
    long_text = "あ" * 600 + "。" + "い" * 600 + "。"
    result = _trim_at_sentence(long_text)
    assert len(result) <= 1000 and result.endswith("。")

def test_trim_extends_to_next_sentence_end():
    # 上限 (1000) までの範囲では文末が手前 (101字目) にしか無い場合、
    # 文の途中で切らず、上限を超えて次の文末まで延長する
    long_text = "あ" * 100 + "。" + "い" * 2000 + "。"
    result = _trim_at_sentence(long_text)
    assert result == long_text and result.endswith("。")

def test_trim_hard_cut_only_when_no_sentence_end():
    result = _trim_at_sentence("あ" * 2000)  # 文末が一切無い場合の最終手段
    assert len(result) == 1000

def test_character_profile_known():
    profile = character_profile("ずんだもん")
    assert "なのだ" in profile and "ボク" in profile

def test_character_profile_fallback():
    profile = character_profile("未登録キャラ")
    assert "未登録キャラ" in profile

from app.services.synthesis import SynthesisService, _merge_wavs, split_text_for_synthesis
import wave

def test_split_short_text_single_chunk():
    assert split_text_for_synthesis("短い文です。", 100) == ["短い文です。"]

def test_split_long_text_at_sentence_boundaries():
    text = "あ" * 40 + "。" + "い" * 40 + "。" + "う" * 40 + "。"
    chunks = split_text_for_synthesis(text, 100)
    assert len(chunks) == 2                       # 41 + 41 = 82 字まで1断片、残りが2断片目
    assert all(len(c) <= 100 for c in chunks)
    assert "".join(chunks) == text                 # 文字は失われない
    assert all(c.endswith("。") for c in chunks)   # 文の途中で切らない

def test_split_oversize_sentence_by_comma_and_force():
    text = "あ" * 60 + "、" + "い" * 60 + "。"     # 1文122字: 読点で割る
    chunks = split_text_for_synthesis(text, 100)
    assert all(len(c) <= 100 for c in chunks) and "".join(chunks) == text
    text2 = "あ" * 250 + "。"                     # 読点もない長文: 強制分割
    chunks2 = split_text_for_synthesis(text2, 100)
    assert [len(c) for c in chunks2] == [100, 100, 51] and "".join(chunks2) == text2

def test_merge_wavs_frames(tmp_path):
    def make(name, frames):
        path = tmp_path / name
        with wave.open(str(path), "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(24000)
            w.writeframes(b"\x00\x00" * frames)
        return path
    out = tmp_path / "merged.wav"
    _merge_wavs([make("a.wav", 2400), make("b.wav", 2400)], out)
    with wave.open(str(out), "rb") as w:
        assert w.getnframes() == 2400 + 4800 + 2400   # 断片 + 0.2秒の無音 (4800フレーム) + 断片
        assert w.getframerate() == 24000

import pytest

def test_split_rejects_nonpositive_max_chars():
    with pytest.raises(ValueError):
        split_text_for_synthesis("文章です。", 0)   # 0以下は無限ループ防止のため明示的に弾く

def test_split_empty_text():
    assert split_text_for_synthesis("", 100) == []

def test_split_lossless_with_consecutive_punctuation():
    text = "すごい！！本当ですか？？はい。"
    chunks = split_text_for_synthesis(text, 100)
    assert "".join(chunks) == text

def test_split_exact_boundary():
    text = "あ" * 99 + "。"                       # ちょうど100字
    assert split_text_for_synthesis(text, 100) == [text]
    text2 = "あ" * 100 + "。"                     # 101字は文が割れる
    chunks = split_text_for_synthesis(text2, 100)
    assert all(len(c) <= 100 for c in chunks) and "".join(chunks) == text2

def test_merge_wavs_three_parts_two_gaps(tmp_path):
    def make(name, frames):
        path = tmp_path / name
        with wave.open(str(path), "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(24000)
            w.writeframes(b"\x00\x00" * frames)
        return path
    out = tmp_path / "merged3.wav"
    _merge_wavs([make("a.wav", 1000), make("b.wav", 1000), make("c.wav", 1000)], out)
    with wave.open(str(out), "rb") as w:
        assert w.getnframes() == 3000 + 4800 * 2   # 断片×3 + 無音×2

def test_synthesize_chunk_failure_cleans_up(tmp_path, monkeypatch, make_runtime):
    import asyncio
    from app.config import Settings
    calls = {"n": 0}
    async def flaky(self, text, speaker_id, speed):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("boom")
        return _tiny_wav_bytes()
    monkeypatch.setattr(SynthesisService, "_synth_one", flaky)
    text = "あ" * 40 + "。" + "い" * 40 + "。" + "う" * 40 + "。"
    with pytest.raises(RuntimeError):
        service = SynthesisService(make_runtime(settings=Settings(audio_tmp_dir=tmp_path)))
        asyncio.run(service.synthesize(text, 3, 1.0))
    assert list(tmp_path.glob("*.wav")) == []       # 断片・結果とも残らない

def _tiny_wav_bytes() -> bytes:
    import io
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(24000)
        w.writeframes(b"\x00\x00" * 240)
    return buf.getvalue()
