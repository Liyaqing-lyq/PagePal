"""问答链路的口语增强与安全兜底单测（不依赖外部服务）。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.agents.interaction.qa import (_ensure_citations, _expand_quantity,
                                           _page_no_from, _safety_note)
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


if __name__ == "__main__":
    for name, fn in sorted(list(globals().items())):
        if name.startswith("test_"):
            fn()
            print(f"  ✓ {name}")
    print("qa helpers 测试通过")
