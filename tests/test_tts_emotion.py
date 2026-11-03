"""TTS 情绪通道回归测试。

踩过的坑：早期把 "用X的语气说：" 拼进 input 传给硅基流动 /v1/audio/speech，
该接口没有 instruct 字段，于是整句被原样朗读（"用温柔安抚的语气的语气说…"）。
情绪必须只走参数通道：音色 + 语速 + 句末韵律标点。
"""

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import backend.services.voice_client as vc
from backend.agents.generation.voice import _emotion_text, _speed_for


class _FakeResp:
    status_code = 200
    content = b"RIFF" + b"\x00" * 5000


_captured = {}


def _fake_post(url, headers=None, json=None, timeout=None):
    _captured.clear()
    _captured.update(json or {})
    return _FakeResp()


def test_emotion_never_injected_into_input():
    vc.requests.post = _fake_post          # 不真发请求，只抓 payload
    gen = vc.SiliconFlowTTS("https://api.siliconflow.cn/v1/audio/speech", "k")
    out = Path(tempfile.mkdtemp()) / "a.wav"
    ok = gen.infer_text("我会记住你们的。", output_file=str(out),
                        emotion="温柔安抚的语气", speed=1.1)
    assert _captured["input"] == "我会记住你们的。"
    assert "语气" not in _captured["input"]
    assert abs(_captured["speed"] - 1.1) < 1e-6
    assert ok or out.exists()             # 合成结果取决于本机 ffmpeg，不强求


def test_emotion_text_only_adds_punctuation():
    assert _emotion_text("我会记住你们的", "gentle") == "我会记住你们的。"
    assert _emotion_text("我们出发", "excited") == "我们出发！"
    assert _emotion_text("天亮了！", "happy") == "天亮了！"   # 已有标点不重复
    for k in ("gentle", "sad", "happy", "excited"):
        assert "语气" not in _emotion_text("我会记住你们的", k)


def test_emotion_speed_ordering():
    assert _speed_for("excited") > _speed_for("gentle") > _speed_for("sad")


if __name__ == "__main__":
    for name, fn in sorted(list(globals().items())):
        if name.startswith("test_"):
            fn()
            print(f"  ✓ {name}")
    print("tts emotion 测试通过")
