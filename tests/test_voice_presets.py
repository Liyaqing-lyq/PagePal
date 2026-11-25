"""语音指令表回归：数据完整性 + 后端答案语种跟随。

覆盖指令表的说法变体与双语问答，
问题是哪个语种回答就用哪个语种」。
"""

import json
import re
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
        assert len(ps) >= 50, f"{bid} 指令条目不足 50 条"
        total += len(ps)
        for p in ps:
            assert p.get("phrases"), f"{bid}/{p['no']} 没有可识别说法"
            assert p.get("type"), f"{bid}/{p['no']} 缺 type"
            if p["type"] == "ask":
                assert p.get("answer_zh"), f"{bid}/{p['no']} 缺中文答案"
                assert p.get("answer_en"), f"{bid}/{p['no']} 缺英文答案"
                assert p.get("page"), f"{bid}/{p['no']} 缺出处页"
        # 每个编号都要有对应指令
        idx = json.loads(INDEX.read_text(encoding="utf-8"))["books"][bid]
        demo_nos = {str(s["no"]) for s in idx["demo"]}
        assert demo_nos == {str(p["no"]) for p in ps}, f"{bid} 演示步骤未全覆盖"
        qa_n = sum(1 for p in ps if p["type"] == "ask")
        assert qa_n == len(idx["qa"]), f"{bid} 问答指令数与 qa 不一致"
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


def test_mixed_language_aliases_compiled():
    """角色名拼音与中文写法、音译变体都要有对应说法。"""
    d = json.loads(PRESETS.read_text(encoding="utf-8"))
    cn = d["books"]["book_e317cdf3_redraw"]["presets"]
    p39 = next(p for p in cn if p["no"] == "39")
    phrases = set(p39["phrases"])
    assert "What did 小满 say?" in phrases, "缺中文人名混排说法"
    assert "啊has did小满say" in phrases, "缺 ASR 音译误识说法"
    # 不是只补一句：凡出现英文角色名的问答，都要有中英混排说法
    def has_mixed(p):
        return any(re.search(r"[A-Za-z]", s) and re.search(r"[\u4e00-\u9fff]", s)
                   for s in p["phrases"])
    named = [p for p in cn if p["type"] == "ask"
             and any(re.search(r"Xiaoman|Huahua|Huangmituan", s, re.I)
                     for s in p["phrases"])]
    assert len(named) >= 4, f"含英文人名的问答只有 {len(named)} 条"
    missing = [p["no"] for p in named if not has_mixed(p)]
    assert not missing, f"这些问答缺中英混排说法: {missing}"

    idx = json.loads(INDEX.read_text(encoding="utf-8"))
    al = idx["books"]["book_e317cdf3_redraw"]["qa"]["What did Xiaoman say?"]["aliases"]
    assert "What did 小满 say?" in al and "啊has did小满say" in al, \
        "后端 demo_answer 的别名没同步"


def test_english_preset_questions_registered():
    """英文绘本（cinema）的英文问句全部登记在系统里，后端也认音译别名。"""
    idx = json.loads(INDEX.read_text(encoding="utf-8"))["books"]["cinema"]
    presets = json.loads(PRESETS.read_text(encoding="utf-8"))["books"]["cinema"]["presets"]
    ask = [p for p in presets if p["type"] == "ask"]
    assert len(ask) == 18, f"英文绘本问答指令 {len(ask)} 条，应为 18 条"
    for p in ask:
        assert p.get("answer_zh") and p.get("answer_en") and p.get("page"), \
            f"{p['no']} 缺双语答案或出处页"
        assert any(re.search(r"[A-Za-z]", s) for s in p["phrases"]), \
            f"{p['no']} 没有英文说法"
        assert p["text"] in idx["qa"], f"{p['text']} 没登记进 scene_index 的 qa"
    assert "外 no musicals?" in idx["qa"]["Why no musicals?"]["aliases"], \
        "英文问句的中文音译说法没回写后端别名"

    from backend.services import scene_index as si
    si._cache = None
    si._cache_mtime = 0.0
    r = si.demo_answer("cinema", "外 no musicals?", lang="en")
    assert r and r["page"] == 3 and r["lang"] == "en"
    r2 = si.demo_answer("cinema", "位置 film?", lang="en")
    assert r2 and r2["page"] == 1 and "Kung Fu" in r2["answer"]


if __name__ == "__main__":
    for name, fn in sorted(list(globals().items())):
        if name.startswith("test_"):
            fn()
            print(f"  ✓ {name}")
    print("voice preset 测试通过")
