"""语音助手回归测试：智能指令解析 + 前端接线 + 静态资源可访问。

对应用户需求「语音需要智能识别指令，如寻找关键字等，不止是控播」。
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


def _cmd(t, v=None):
    return {"type": t} if v is None else {"type": t, "value": v}


# (听到的文本, 期望指令)；覆盖控播、找关键字、翻页、智能提问、否定句与闲聊
CASES = [
    # ---- 控播（原有能力不能退化） ----
    ("播放", _cmd("play")),
    ("请播放", _cmd("play")),
    ("开始播放吧", _cmd("play")),
    ("波放", _cmd("play")),
    ("放动画", _cmd("play")),
    ("播吧", _cmd("play")),
    ("暂停", _cmd("pause")),
    ("暂停一下", _cmd("pause")),
    ("暂停播放", _cmd("pause")),   # 含「播放」但必须先判暂停
    ("停一下", _cmd("pause")),
    ("别播了", _cmd("pause")),
    ("继续", _cmd("resume")),
    ("继续播放", _cmd("resume")),
    ("接着放", _cmd("resume")),
    ("再放一遍", _cmd("resume")),
    ("重播", _cmd("replay")),
    ("从头放", _cmd("replay")),
    # ---- 找关键字（本轮新增） ----
    ("找一找积木城堡", _cmd("find", "积木城堡")),
    ("寻找关键字 城堡", _cmd("find", "城堡")),
    ("找找小狗", _cmd("find", "小狗")),
    ("哪里有小狗", _cmd("find", "小狗")),
    ("积木城堡在哪里", _cmd("find", "积木城堡")),
    ("关键字：吸尘器", _cmd("find", "吸尘器")),
    ("继续找积木", _cmd("find", "积木")),   # 不能被「继续」抢走
    ("帮我找一下城堡", _cmd("find", "城堡")),
    # ---- 中文绘本 50 步演示脚本新增句式 ----
    ("查找“我又不是故意的”", _cmd("find_text", "我又不是故意的")),
    ("找到“还不倒”", _cmd("find_text", "还不倒")),
    ("查找“生日快乐”", _cmd("find_text", "生日快乐")),
    ("查找文字“Kung Fu”", _cmd("find_text", "Kung Fu")),
    ("高亮“积木城堡”", _cmd("highlight", "积木城堡")),
    ("高亮文字“POPCORN”", _cmd("highlight", "POPCORN")),
    ("高亮这句话", _cmd("highlight_last", "")),
    ("找到搭了九块积木的画面", _cmd("find", "搭了九块积木的画面")),
    ("找到两人吵架的画面", _cmd("find", "两人吵架的画面")),
    ("找到结尾的城堡", _cmd("find", "结尾的城堡")),   # 不带"的画面"后缀
    ("结束播放", _cmd("stop")),
    ("Pause", _cmd("pause")),
    ("Play", _cmd("play")),
    # ---- 翻页 ----
    ("翻到第三页", _cmd("page", 3)),
    ("跳到第 12 页", _cmd("page", 12)),
    ("翻到第十页", _cmd("page", 10)),
    ("第 5 页", _cmd("page", 5)),
    ("下一页", _cmd("next")),
    ("上一页", _cmd("prev")),
    ("找一找第3页", _cmd("page", 3)),
    # ---- 智能提问（交给后端 NLU） ----
    ("讲讲这一页", _cmd("ask", "讲讲这一页")),
    ("为什么他哭了", _cmd("ask", "为什么他哭了")),
    ("小满是谁", _cmd("ask", "小满是谁")),
    # ---- 不该触发 ----
    ("不要暂停", None),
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
    assert 'id="btn-voice"' in html, "控制条缺少语音助手开关"
    assert 'id="voice-state"' in html, "缺少实时状态显示"
    assert "/static/voice_control.js" in html, "没有引入 voice_control.js"
    assert "VoiceControl.mount(" in html, "没有初始化语音助手"
    assert "voiceCtl.suspend()" in html and "voiceCtl.resume()" in html, \
        "语音提问没有做麦克风让路"
    # 智能指令必须真的接到阅读页已有能力上
    assert "findKeyword:" in html, "没有接「找一找」"
    assert "findInBook(kw)" in html, "找关键字没有复用页面查找"
    assert "gotoPage:" in html, "没有接翻页"
    assert "goPage(i)" in html, "翻页没有落到页面切换"
    assert "ask:" in html and "askQuestion(q, preset)" in html, "没有接智能提问"
    assert "lastWord" in html and "q = q || lastWord" in html, \
        "「高亮这句话」没有接上一次查找的词"
    assert 'case "highlight_last":' in JS.read_text(encoding="utf-8"), \
        "语音解析器没有处理「高亮这句话」"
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


def test_backend_nlu_supports_find_scene():
    """智能提问的兜底：后端 NLU 必须能判 find_scene（跳页/高亮）。"""
    nlu = (ROOT / "backend" / "agents" / "interaction" /
           "query_nlu.py").read_text(encoding="utf-8")
    assert "find_scene" in nlu
    assert "找一找" in nlu


def test_preset_whitelist_full_coverage():
    """两本 50 步脚本编译出的每一条预设，原句都必须命中且类型不跑偏。"""
    script = (
        "const V=require('./frontend/static/voice_control.js');"
        "const P=require('./frontend/static/voice_presets.js');"
        "var bad=[];"
        "Object.keys(P.books).forEach(function(bid){"
        "  P.books[bid].presets.forEach(function(p){"
        "    var m=V.matchPreset(p.text,bid);"
        "    if(!m||m.preset.type!==p.type) bad.push(bid+'/'+p.no+'/'+p.text);"
        "  });"
        "});"
        "console.log(JSON.stringify(bad));"
    )
    bad = json.loads(_node(script))
    assert not bad, "预设原句未命中: " + str(bad[:8])


def test_preset_lang_follows_question():
    """同一语义换成中文或英文问，答案必须用对应语种；ASR 误识也要救回。"""
    cases = [
        # (book_id, 听到的话, 期望 type, 期望 lang, 答案里应出现的关键片段)
        ("cinema", "Which film?", "ask", "en", "Kung Fu Charlie"),
        ("cinema", "which film", "ask", "en", "Kung Fu Charlie"),
        ("cinema", "哪部电影", "ask", "zh", "功夫查理"),
        ("cinema", "What food is there", "ask", "en", "popcorn"),
        ("cinema", "有什么吃的", "ask", "zh", "爆米花"),
        ("cinema", "PAUSE", "pause", "en", ""),
        ("book_e317cdf3_redraw", "他们在搭什么？", "ask", "zh", "积木城堡"),
        ("book_e317cdf3_redraw", "What are they building?", "ask", "en", "block castle"),
        ("book_e317cdf3_redraw", "What happened?", "ask", "en", "Achoo"),
        ("book_e317cdf3_redraw", "发生了什么", "ask", "zh", "阿嚏"),
        ("book_e317cdf3_redraw", "Why are they angry?", "ask", "en", "blamed each other"),
        ("book_e317cdf3_redraw", "他们为什么生气", "ask", "zh", "互相埋怨"),
        ("book_e317cdf3_redraw", "波放", "play", "zh", ""),
        ("book_e317cdf3_redraw", "找到搭九块积木的画面", "find", "zh", ""),
    ]
    payload = json.dumps(cases, ensure_ascii=False)
    script = (
        "const V=require('./frontend/static/voice_control.js');"
        f"const c={payload};"
        "console.log(JSON.stringify(c.map(function(x){"
        "  var m=V.matchPreset(x[1],x[0]);"
        "  return m?{t:m.preset.type,l:m.lang,a:m.answer}:null;"
        "})));"
    )
    got = json.loads(_node(script))
    for (bid, text, want_type, want_lang, frag), m in zip(cases, got):
        assert m, f"{text!r} 未命中预设"
        assert m["t"] == want_type, f"{text!r} -> {m['t']}，应为 {want_type}"
        assert m["l"] == want_lang, f"{text!r} 语种 {m['l']}，应为 {want_lang}"
        if frag:
            assert frag.lower() in m["a"].lower(), \
                f"{text!r} 答案缺 {frag!r}: {m['a'][:60]!r}"


def test_preset_no_false_positive():
    """闲聊与否定句不该被白名单误命中，要留给原有开放解析。"""
    script = (
        "const V=require('./frontend/static/voice_control.js');"
        "const t=['今天天气真好','不要暂停','取消播放','讲讲这一页','小满是谁','',"
        "'asdfgh'];"
        "console.log(JSON.stringify(t.map(function(x){"
        "  return V.matchPreset(x,'cinema')?'hit':null;})))"
    )
    got = json.loads(_node(script))
    assert all(x is None for x in got), got


def test_preset_wiring():
    """阅读页 / 演示站 / 构建脚本都必须真的接上预设数据。"""
    html = READ_HTML.read_text(encoding="utf-8")
    assert "/static/voice_presets.js" in html, "阅读页没引入预设数据"
    assert "getBookId:" in html, "没有按当前书查预设表"
    assert "clickHotspot:" in html, "预设点击子步没接信息卡"
    assert "VoiceControl.matchPreset(question" in html, "文本提问没走预设白名单"
    js = JS.read_text(encoding="utf-8")
    assert "PRESET_THRESHOLD" in js and "function matchPreset" in js
    assert "answer_zh" in js and "answer_en" in js, "答案没有按语种选择"

    live = (ROOT / "frontend" / "live_demo" / "index.html").read_text(encoding="utf-8")
    assert 'src="voice_presets.js"' in live and 'src="voice_control.js"' in live
    assert "execPreset(pm,t)" in live, "线上演示站没接预设命中"
    build = (ROOT / "scripts" / "build_live_demo.py").read_text(encoding="utf-8")
    assert '"presets"' in build and "voice_presets.js" in build


if __name__ == "__main__":
    for name, fn in sorted(list(globals().items())):
        if name.startswith("test_"):
            fn()
            print(f"  ✓ {name}")
    print("voice control 测试通过")
