"""语音预设指令集回归：数据完整性 + 后端答案语种跟随。

对应用户需求「按 50 条测试集预设我可能会说什么，在这 50 条里做识别和回答，
问题是哪个语种回答就用哪个语种」。
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

PRESETS = ROOT / "data" / "voice_presets.json"
INDEX = ROOT / "data" / "scene_index.json"


def test_preset_data_integrity():
    d = json.loads(PRESETS.read_text(encoding="utf-8"))
    books = d["books"]
    assert set(books) == {"cinema", "book_e317cdf3_redraw"}
    total = 0
    for bid, b in books.items():
        ps = b["presets"]
        assert len(ps) >= 50, f"{bid} 预设不足 50 条"
        total += len(ps)
        for p in ps:
            assert p.get("phrases"), f"{bid}/{p['no']} 没有可识别说法"
            assert p.get("type"), f"{bid}/{p['no']} 缺 type"
            if p["type"] == "ask":
                assert p.get("answer_zh"), f"{bid}/{p['no']} 缺中文答案"
                assert p.get("answer_en"), f"{bid}/{p['no']} 缺英文答案"
                assert p.get("page"), f"{bid}/{p['no']} 缺出处页"
        # 脚本里每个编号都要有对应预设
        idx = json.loads(INDEX.read_text(encoding="utf-8"))["books"][bid]
        demo_nos = {str(s["no"]) for s in idx["demo"]}
        assert demo_nos == {str(p["no"]) for p in ps}, f"{bid} 演示步骤未全覆盖"
        qa_n = sum(1 for p in ps if p["type"] == "ask")
        assert qa_n == len(idx["qa"]), f"{bid} 问答预设数与 qa 不一致"
    assert total == 116, total


def test_scene_index_bilingual_answers():
    """scene_index.json 里每条问答都要有中英答案与别名，供后端兜底链路使用。"""
    d = json.loads(INDEX.read_text(encoding="utf-8"))
    for bid, b in d["books"].items():
        for q, v in b["qa"].items():
            assert v.get("answer_zh"), f"{bid}/{q} 缺 answer_zh"
            assert v.get("answer_en"), f"{bid}/{q} 缺 answer_en"
            assert v.get("aliases"), f"{bid}/{q} 缺中英别名"


def test_backend_demo_answer_follows_question_lang():
    """后端 demo_answer 也要按传入语种选答案，且认得中英别名。"""
    from backend.services import scene_index as si
    si._cache = None
    si._cache_mtime = 0.0

    zh = si.demo_answer("cinema", "Which film?", lang="zh")
    en = si.demo_answer("cinema", "Which film?", lang="en")
    assert zh and en and zh["lang"] == "zh" and en["lang"] == "en"
    assert "功夫查理" in zh["answer"] and "Kung Fu Charlie" in en["answer"]

    # 中文别名命中英文书的英文问句 -> 中文回答
    alias = si.demo_answer("cinema", "哪部电影", lang="zh")
    assert alias and "功夫查理" in alias["answer"]

    # 中文书的英文问句用英文问 -> 英文答；换成中文问 -> 中文答
    en2 = si.demo_answer("book_e317cdf3_redraw", "Why are they angry?", lang="en")
    zh2 = si.demo_answer("book_e317cdf3_redraw", "他们为什么生气", lang="zh")
    assert en2 and "blamed each other" in en2["answer"]
    assert zh2 and "互相埋怨" in zh2["answer"]


def test_qa_answer_uses_question_lang():
    """qa.answer 走离线标准答案时，语种由用户原话决定（NLU 改写不影响）。"""
    from backend.agents.interaction import qa
    text, _ = qa.answer("cinema", "Which film?", lang="zh", original="哪部电影")
    assert "功夫查理" in text, text[:120]
    text2, _ = qa.answer("cinema", "Which film?", lang="en", original="Which film?")
    assert "Kung Fu Charlie" in text2, text2[:120]


if __name__ == "__main__":
    for name, fn in sorted(list(globals().items())):
        if name.startswith("test_"):
            fn()
            print(f"  ✓ {name}")
    print("voice preset 测试通过")
