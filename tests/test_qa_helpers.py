"""问答链路的口语增强与安全兜底单测（不依赖外部服务）。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.agents.interaction.qa import (_FIND_RE, _SUMMARY_RE, _QA_SYSTEM,
                                           _NO_ANSWER, _ensure_citations,
                                           _expand_quantity, _page_no_from,
                                           _safety_note, lang_of)
from backend.schemas import VideoSegment


def _seg(page):
    return VideoSegment(book_id="b", video_id="v", segment_id=f"seg_p{page:03d}",
                        t_start=0, t_end=5, page_no=page, caption="")


def test_page_number_parsing():
    assert _page_no_from("第三页讲了什么") == 3
    assert _page_no_from("第 2 页有什么") == 2
    assert _page_no_from("第十二页") == 12
    assert _page_no_from("第二十页") == 20
    assert _page_no_from("小熊在做什么") is None


def test_quantity_expansion():
    assert "一群" in _expand_quantity("星星鱼有多少？")
    assert "几只" in _expand_quantity("小鸭子有几只")
    assert _expand_quantity("月亮船是什么颜色") == "月亮船是什么颜色"


def test_citations_completed_for_cross_page():
    text = "先讲出发，最后讲回家。\n出处：第1页"
    out = _ensure_citations(text, [_seg(1), _seg(2), _seg(3)])
    assert "第2页" in out and "第3页" in out
    assert out.count("出处") == 1          # 不重复造出处行


def test_citations_untouched_without_cite_line():
    text = "这个书里好像没有讲哦，我们看看别的吧"
    assert _ensure_citations(text, [_seg(1)]) == text


def test_safety_note_on_risky_question():
    out = _safety_note("怎么才能让我家的床飞起来？", "拍拍小床就飞啦。")
    assert "大人" in out


def test_safety_note_skips_when_already_warned():
    text = "现实里的床不会飞哦，要大人陪着。"
    assert _safety_note("怎么才能让我家的床飞起来？", text) == text


def test_safety_note_ignores_normal_question():
    q = "星星鱼在做什么？"
    assert _safety_note(q, "它们在打招呼。") == "它们在打招呼。"


# ---------------- 问答语言跟随（中文问中文答 / 英文问英文答） ----------------

def test_lang_of_question():
    assert lang_of("小满搭了几块积木？") == "zh"
    assert lang_of("第三页讲了什么") == "zh"
    assert lang_of("What did Xiaoman say?") == "en"
    assert lang_of("Which page has the tower?") == "en"
    assert lang_of("小满的 card 在哪里") == "zh"   # 中文夹英文词仍算中文
    assert lang_of("?") == "zh"                    # 无语言信号默认中文


def test_bilingual_prompts_and_fallbacks():
    assert "Answer in English" in _QA_SYSTEM["en"]
    assert "出处" in _QA_SYSTEM["zh"]
    assert "书里" in _NO_ANSWER["zh"]
    assert not any("\u4e00" <= c <= "\u9fff" for c in _NO_ANSWER["en"])


def test_english_and_chinese_page_number():
    assert _page_no_from("第十二页") == 12
    assert _page_no_from("What's on Page 3?") == 3
    assert _page_no_from("show me page 11") == 11


def test_english_quantity_expansion_has_no_chinese():
    out = _expand_quantity("How many blocks are there?", "en")
    assert "一群" not in out and "several" in out
    assert "一群" in _expand_quantity("积木有多少", "zh")


def test_english_intents_detected():
    assert _FIND_RE.search("Find the page with the tower")
    assert _FIND_RE.search("找到搭积木的画面")
    assert _SUMMARY_RE.search("What is the whole story about?")
    assert _SUMMARY_RE.search("这个故事讲了什么")


def test_english_citations_completed():
    text = ("The friends build a tower together.\n"
            "Source: Page 1")
    out = _ensure_citations(text, [_seg(1), _seg(2), _seg(3)], "en")
    assert "Page 2" in out and "Page 3" in out
    assert "第2页" not in out
    assert out.count("Source:") == 1


def test_english_safety_note_in_english():
    out = _safety_note("Can you make my bed fly?",
                       "Sure, flap the sheets and up it goes!", "en")
    assert "grown-up" in out and "real life" in out
    assert not any("\u4e00" <= c <= "\u9fff" for c in out)


def test_answer_language_follows_question():
    """端到端（LLM 用假实现）：中文问走中文提示词/中文答案，英文问走英文。"""
    from unittest.mock import patch
    from backend.agents.interaction import qa
    from backend.schemas import VideoSegment

    segs = [VideoSegment(book_id="b", video_id="v", segment_id=f"seg_p{p:03d}",
                         t_start=0, t_end=5, page_no=p,
                         caption="小满搭积木") for p in (1, 2, 3)]

    class Index:
        def __init__(self, data):
            self.segments = {"b": data}

        def search(self, book_id, query):
            return [(s, 0.99) for s in self.segments[book_id][:2]]

    class FakeLLM:
        seen = {}

        def __init__(self, system_prompt="", model=""):
            FakeLLM.seen["system"] = system_prompt

        def call(self, prompt, **kw):
            FakeLLM.seen["prompt"] = prompt
            if "Answer in English" in (FakeLLM.seen.get("system") or ""):
                return ("They built a tall tower together.\nSource: Page 1", True)
            return ("他们一起搭了高高的积木城堡。\n出处：第1页", True)

        def call_json(self, prompt, **kw):
            return {"query": ""}

    qa._cache.clear()
    with patch.object(qa, "get_index", lambda: Index(segs)), \
            patch.object(qa, "LLMClient", FakeLLM):
        zh_text, _ = qa.answer("b", "第二页讲了什么？")
        assert "出处：第1页" in zh_text and "小朋友问" in FakeLLM.seen["prompt"]
        assert "Answer in English" not in FakeLLM.seen["system"]

        en_text, _ = qa.answer("b", "What happened on page 2?")
        assert "Source: Page 1" in en_text
        assert "The child asks" in FakeLLM.seen["prompt"]
        assert "Answer in English" in FakeLLM.seen["system"]
        # 英文答案正文不能夹中文（证据里的中文只当素材）
        assert not any("\u4e00" <= c <= "\u9fff" for c in en_text)

    # 零证据降级话术同样跟语言走
    qa._cache.clear()
    with patch.object(qa, "get_index", lambda: Index([])), \
            patch.object(qa, "LLMClient", FakeLLM):
        zh_down, _ = qa.answer("b", "月亮船是什么颜色？")
        en_down, _ = qa.answer("b", "What color is the moon boat?")
    assert "书里" in zh_down
    assert not any("\u4e00" <= c <= "\u9fff" for c in en_down)


def test_chinese_question_on_english_book_uses_translation():
    """英文绘本被中文提问：零召回时翻成英文再检索，答案仍是中文。"""
    from unittest.mock import patch
    from backend.agents.interaction import qa
    from backend.schemas import VideoSegment

    en_seg = VideoSegment(book_id="b", video_id="v", segment_id="s1",
                          t_start=0, t_end=5, page_no=2,
                          caption="Xiaoman builds a tall block tower")

    class Index:
        segments = {"b": [en_seg]}
        calls = []

        def search(self, book_id, query):
            Index.calls.append(query)
            hit = any(w in query.lower() for w in ("tower", "build", "xiaoman"))
            return [(en_seg, 0.99)] if hit else []

    class FakeLLM:
        json_prompts = []

        def __init__(self, system_prompt="", model=""):
            pass

        def call(self, prompt, **kw):
            return ("他们搭了一座高高的积木塔。\n出处：第2页", True)

        def call_json(self, prompt, **kw):
            FakeLLM.json_prompts.append(prompt)
            return {"query": "What did Xiaoman build with the blocks?"}

    qa._cache.clear()
    Index.calls.clear()
    FakeLLM.json_prompts.clear()
    with patch.object(qa, "get_index", lambda: Index()), \
            patch.object(qa, "LLMClient", FakeLLM):
        text, _ = qa.answer("b", "小满用积木搭了什么？", lang="zh")
    assert "出处：第2页" in text
    assert len(Index.calls) == 2                       # 原问 + 翻译后再查
    assert any("Translate" in p for p in FakeLLM.json_prompts)


if __name__ == "__main__":
    for name, fn in sorted(list(globals().items())):
        if name.startswith("test_"):
            fn()
            print(f"  ✓ {name}")
    print("qa helpers 测试通过")
