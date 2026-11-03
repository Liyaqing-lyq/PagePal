"""朗读净化回归测试：模型吐 JSON/占位符时不能把杂音念出来。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.services.text_clean import speakable, is_speakable


def test_dict_string_extracts_description():
    dirty = ("{'vlm_description': '小熊阿吉的小床变成月亮船。', "
             "'characters': ['小熊阿吉'], 'image_regions': [{'bbox': [0.0, 1.0]}]}")
    assert speakable(dirty) == "小熊阿吉的小床变成月亮船"
    assert is_speakable(speakable(dirty))


def test_placeholders_and_slashes_removed():
    assert "xxx" not in speakable("《xxx》/TODO **重点** 月亮船 起航啦").lower()
    assert "/" not in speakable("夜里，小熊阿吉 / 小床变成船")
    assert "\\" not in speakable("月亮船漂呀漂\\n一群星星鱼游过来")


def test_stage_direction_removed_but_role_kept():
    assert speakable("小熊阿吉（轻声地）：我们出发吧！") == "小熊阿吉：我们出发吧！"
    assert speakable("小熊阿吉: 出发！").startswith("小熊阿吉")


def test_meta_instruction_removed():
    """情绪提示写进正文时会被念出来，必须剥掉。"""
    assert speakable("用温柔安抚的语气说：宝宝别怕。") == "宝宝别怕"
    assert speakable("温柔安抚的语气：小熊困了，该睡觉啦") == "小熊困了，该睡觉啦"
    assert speakable("用兴奋的口吻念：我们出发啦") == "我们出发啦"
    # 正常叙述不能被误伤
    assert speakable("小鸟用清脆的声音唱歌，很好听。") == "小鸟用清脆的声音唱歌，很好听"


def test_gibberish_not_speakable():
    assert not is_speakable(speakable("bbox region_type null None vlm_description"))
    assert not is_speakable("")
    assert is_speakable("正常的一句旁白：天边慢慢亮起来了。")


if __name__ == "__main__":
    for name, fn in sorted(list(globals().items())):
        if name.startswith("test_"):
            fn()
            print(f"  ✓ {name}")
    print("text_clean 测试通过")
