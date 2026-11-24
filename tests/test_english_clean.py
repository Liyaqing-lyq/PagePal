"""英文绘本「乱码/动画文字」清理的回归测试。

覆盖用户在 2026-11-24 提的三件事：
  1. 英文绘本页面/结构化数据里的中文幻觉文本与 OCR 碎片要清掉；
  2. 图生视频提示词里绝不能出现中文（模型会把它画成画面字幕）；
  3. 阅读页展示层对英文书做净化，对中文书零回归。
"""

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")


def test_display_clean_english():
    from backend.services.text_clean import clean_display_text
    # 混排行：抠掉中文但保住同一行的英文
    assert clean_display_text(
        "A green moon elf jumps out. 公主被吓了一跳 <SFX>惊吓音效</SFX>",
        True) == "A green moon elf jumps out."
    # 纯中文描述 / 纯标点不能留成一行符号
    assert clean_display_text("戴着皇冠的红发公主被月亮精灵吓了一跳。", True) == ""
    # OCR 招牌碎片
    assert clean_display_text(
        "ISOORE\nI like to go to the cinema to see films.", True
    ) == "I like to go to the cinema to see films."
    # 中文书 english_only=False 必须原样返回（零回归）
    zh = "滴答滴答，下雨了。小满、花花只好在家里玩。"
    assert clean_display_text(zh, False) == zh


def test_language_detection():
    from backend.services.text_clean import looks_english_book
    assert looks_english_book(["Two pictures hang on the wall.",
                               "I like to go to the cinema."])
    assert not looks_english_book(["滴答滴答，下雨了。",
                                  "三块、四块、五块，积木城堡没有倒。"])
    assert not looks_english_book([])


def test_video_prompt_never_contains_chinese():
    """英文绘本旧成片被烧进中文白字，根因是中文剧情文本进了 i2v prompt。"""
    import os
    os.environ["KEYFRAME_MODE"] = "original"
    from backend.agents.generation import videogen
    # 即使 shot 里混进中文事件，最终提交的提示词也必须纯英文
    shot = {"event": "小明推着吸尘器，准备在客厅里开一场生日派对表演。",
            "narration": "看！我的表演要开始了！", "duration_s": 6}
    p = videogen._ascii_prompt(videogen._prompt(shot))
    assert not CJK.search(p), f"提示词里仍有汉字：{p}"
    assert "captions" in p and "do not add" in p.lower()
    # 直接给 _ascii_prompt 一段中文也必须被剔干净
    assert not CJK.search(videogen._ascii_prompt("中文字幕 小明推着吸尘器"))


def test_structured_data_is_clean():
    """清洗后的 cinema 结构化数据里不能再有汉字/纯标点场景描述。"""
    st = ROOT / "output" / "cinema" / "structured"
    if not st.exists():
        return  # 产物目录不在版本库里，跳过
    for f in sorted(st.glob("*.json")):
        d = json.loads(f.read_text(encoding="utf-8"))
        assert not CJK.search(json.dumps(d, ensure_ascii=False)), \
            f"{f.name} 仍含汉字"
    segs = json.loads((st / "segments.json").read_text(encoding="utf-8"))
    for s in segs:
        assert re.search(r"[A-Za-z]{3,}", s.get("vlm_scene") or ""), \
            f"第{s.get('page_no')}页 vlm_scene 不是英文句子"
        assert not CJK.search(s.get("caption") or "")


def test_scripts_exist():
    for name in ("clean_english_book.py", "clean_english_video.py",
                 "erase_video_text.py"):
        assert (ROOT / "scripts" / name).exists(), f"缺少 {name}"


if __name__ == "__main__":
    for name, fn in sorted(list(globals().items())):
        if name.startswith("test_"):
            fn()
            print(f"  ✓ {name}")
    print("english clean 测试通过")
