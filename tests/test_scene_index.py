"""演示场景索引回归：中英文两本绘本的找画面 / 文字 / 热点 / 固定问答。

企业赛 50 步脚本依赖 data/scene_index.json 里的离线确定性答案，
这里锁死页码映射与坐标合法性，避免后续改数据把演示链路改歪。
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.services import scene_index as si  # noqa: E402

CN = "book_e317cdf3_redraw"
EN = "cinema"


def _valid_bbox(b):
    return (isinstance(b, list) and len(b) == 4
            and all(isinstance(v, (int, float)) and 0 <= v <= 1 for v in b)
            and b[0] < b[2] and b[1] < b[3])


def test_both_books_registered():
    assert si.has_book(EN), "英文书未登记"
    assert si.has_book(CN), "中文书未登记"
    assert si.has_book("some_other_book") is False, "未登记的书必须返回空"


def test_chinese_scene_pages():
    """中文书 11 页的脚本短语必须各自命中唯一正确页。"""
    cases = {
        "找到搭了九块积木的画面": 3,
        "找到城堡晃动的画面": 4,
        "找到城堡倒塌的画面": 5,
        "找到两人吵架的画面": 6,
        "找到花花独处的画面": 7,
        "找到小满在草地的画面": 7,
        "找到花花生日的画面": 8,
        "找到小满画卡片的画面": 9,
        "找到小狗叼卡片的画面": 9,
        "找到两人重逢的画面": 10,
        "找到两人拥抱的画面": 11,
        "找到结尾的城堡": 12,
    }
    for q, page in cases.items():
        assert si.find_scene(CN, q) == page, f"{q} 应跳第 {page} 页"


def test_english_scene_unchanged():
    """英文书原有映射零回归。"""
    assert si.find_scene(EN, "找到电影海报的画面") == 1
    assert si.find_scene(EN, "找到机器人的画面") == 13
    assert si.find_scene(EN, "找到会说话的汽车画面") == 23


def test_text_marks_and_hotspots():
    for book, words in ((CN, ["积木城堡", "我又不是故意的", "生日快乐", "还不倒"]),
                        (EN, ["Kung Fu", "braver", "POPCORN", "KARATE"])):
        marks = si.all_text_marks(book)
        for w in words:
            hit = si.lookup_text(book, w)
            assert hit and hit["word"] == w, f"{book} 缺文字 {w}"
            assert _valid_bbox(hit["bbox"]), f"{book} {w} 坐标不合法"
        assert words[0] in marks
        for page, sc in si.scenes(book).items():
            for h in sc.get("hotspots") or []:
                assert h.get("id") and h.get("info"), f"{book} p{page} 热点缺内容"
                assert _valid_bbox(h.get("bbox")), f"{book} p{page} 热点框不合法"


def test_chinese_video_hotspot_boxes():
    """中文重绘书动画画面 != 原书页图：4 个热点必须各有动画画面坐标。"""
    cn = [h for sc in si.scenes(CN).values() for h in (sc.get("hotspots") or [])]
    assert len(cn) == 4
    for h in cn:
        assert _valid_bbox(h.get("bbox_video")), f"{h.get('id')} 缺动画画面坐标"
        assert h["bbox_video"] != h["bbox"], "两套坐标不应相同"
    en = [h for sc in si.scenes(EN).values() for h in (sc.get("hotspots") or [])]
    assert en and all("bbox_video" not in h for h in en), "英文书保持单坐标零回归"


def test_demo_steps_and_answers():
    for book in (EN, CN):
        steps = si.demo_steps(book)
        assert len(steps) >= 50, f"{book} 演示步骤不足 50"
        required = [s for s in steps if s.get("required")]
        assert len(required) == 15, f"{book} 必选项应为 15 个"
        qa_steps = [s for s in steps if s["kind"] == "qa"]
        for s in qa_steps:
            hit = si.demo_answer(book, s["text"])
            assert hit and hit["answer"], f"{book} 问句缺标准答案：{s['text']}"
            assert hit["page"] == s["expect"], f"{book} {s['text']} 出处页不符"
        for s in steps:
            if s["kind"] in ("text", "highlight"):
                word, page = s["expect"].split("@")
                hit = si.lookup_text(book, word)
                assert hit and hit["page"] == int(page), \
                    f"{book} {s['no']} 文字页码不符"


def test_original_text_only_data():
    """两本书逐页原文朗读稿必须存在且不含自造剧情标记。"""
    import json
    for book in (EN, CN):
        f = ROOT / "data" / "original_text" / f"{book}.json"
        assert f.is_file(), f"缺 {book} 原文朗读稿"
        pages = json.loads(f.read_text(encoding="utf-8"))["pages"]
        assert len(pages) >= 11
        for k, v in pages.items():
            assert "<SFX>" not in (v or ""), f"{book} p{k} 残留音效标签"


if __name__ == "__main__":
    for name, fn in sorted(list(globals().items())):
        if name.startswith("test_"):
            fn()
            print(f"  OK {name}")
    print("scene_index 测试通过")
