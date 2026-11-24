"""语音控播回归测试：中文指令解析 + 前端接线 + 静态资源可访问。

对应用户需求「说话控制播放 / 暂停 / 继续」。
voice_control.js 用 UMD 包装，Node 里可以直接 require 跑纯函数用例，
不需要真的开麦克风或连后端 ASR。
"""

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

JS = ROOT / "frontend" / "static" / "voice_control.js"
READ_HTML = ROOT / "frontend" / "static" / "read.html"

# (听到的文本, 期望指令)；覆盖口语、语气词、同音错字和否定句
CASES = [
    ("播放", "play"),
    ("请播放", "play"),
    ("开始播放吧", "play"),
    ("波放", "play"),
    ("放动画", "play"),
    ("播吧", "play"),
    ("暂停", "pause"),
    ("暂停一下", "pause"),
    ("暂停播放", "pause"),   # 含「播放」但必须先判暂停
    ("停一下", "pause"),
    ("别播了", "pause"),
    ("继续", "resume"),
    ("继续播放", "resume"),
    ("接着放", "resume"),
    ("再放一遍", "resume"),
    ("不要暂停", None),      # 否定句不能误触发
    ("取消播放", None),
    ("今天天气真好", None),
    ("", None),
]


def _node(script):
    r = subprocess.run(["node", "-e", script], cwd=str(ROOT),
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def test_js_syntax():
    r = subprocess.run(["node", "--check", str(JS)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_command_parsing():
    cases = json.dumps([[t, w] for t, w in CASES])   # ASCII 转义，避开 Windows 编码
    script = (
        "const V=require('./frontend/static/voice_control.js');"
        f"const c={cases};"
        "console.log(JSON.stringify(c.map(x=>V.parseCommand(x[0]))));"
    )
    got = json.loads(_node(script))
    assert len(got) == len(CASES)
    for (text, want), actual in zip(CASES, got):
        assert actual == want, f"{text!r} -> {actual!r}，应为 {want!r}"


def test_static_asset_and_wiring():
    assert JS.exists(), "缺少 voice_control.js"
    html = READ_HTML.read_text(encoding="utf-8")
    assert 'id="btn-voice"' in html, "控制条缺少语音控播开关"
    assert 'id="voice-state"' in html, "缺少实时状态显示"
    assert "/static/voice_control.js" in html, "没有引入 voice_control.js"
    assert "VoiceControl.mount(" in html, "没有初始化语音控播"
    assert "voiceCtl.suspend()" in html and "voiceCtl.resume()" in html, \
        "语音提问没有做麦克风让路"
    # 后端静态目录必须就是 frontend/static，否则 /static/voice_control.js 404
    app_py = (ROOT / "backend" / "app.py").read_text(encoding="utf-8")
    assert 'app.mount("/static"' in app_py
    assert 'StaticFiles(directory=str(_FRONTEND))' in app_py


def test_fallback_uses_project_asr():
    """降级链路必须走项目自有的 /api/asr，而不是别的外部服务。"""
    src = JS.read_text(encoding="utf-8")
    assert "/api/asr" in src
    assert "MediaRecorder" in src and "Analyser" in src
    assert "SpeechRecognition" in src


if __name__ == "__main__":
    for name, fn in sorted(list(globals().items())):
        if name.startswith("test_"):
            fn()
            print(f"  ✓ {name}")
    print("voice control 测试通过")
