"""音轨编排回归测试：**只念原文**、音效位置、尾部淡出。

对应用户反馈的两类听感问题：
1) "第一页说的东西不对" / "生日页冒出'看小虫子'" —— 旧版让 LLM 自编人物
   台词，还用台词顶替旁白分句，造成串页。2026-11-24 起台词功能整体删除，
   音轨只由「原文旁白 + 音效」组成；
2) "句尾过短、像没说完" —— 片段无缝相接 + 结尾 abrupt 收。
"""

import array
import math
import sys
import tempfile
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.agents.generation.voice import (_plan_track, _tail_fade,
                                             SEG_GAP)


def _texts(seq):
    return [(k, p if isinstance(p, str) else p["text"]) for k, p in seq]


def test_no_dialogue_ever():
    """即使调用方误传了 lines，也绝不能出现 line 片段（兼容旧 shot_plan）。"""
    narr = "夜里，小熊阿吉拍拍小床。<SFX>叮铃</SFX>小床变成月亮船！阿吉坐好，出发啦！"
    got = _texts(_plan_track(narr))
    assert all(k in ("narr", "sfx") for k, _ in got), got
    assert ("sfx", "叮铃") in got
    # 剧情顺序不能反：先拍拍小床，再叮铃，再变月亮船，最后出发
    order = [p for k, p in got if not p.startswith("<SFX>")]
    assert "".join(order).startswith("夜里，小熊阿吉拍拍小床。"), got
    assert "小床变成月亮船" in "".join(order), got


def test_sfx_always_preserved():
    narr = "天亮了。<SFX>鸟叫</SFX>阿吉起床了。"
    got = _texts(_plan_track(narr))
    assert ("sfx", "鸟叫") in got
    assert all(k in ("narr", "sfx") for k, _ in got)


def test_gap_is_positive():
    """无缝相接会让尾音被下一句吞掉，必须留呼吸。"""
    assert SEG_GAP >= 0.2


def test_tail_fade_makes_ending_quiet():
    tmp = Path(tempfile.mkdtemp()) / "tone.wav"
    rate, n = 16000, 8000            # 0.5s @16k
    with wave.open(str(tmp), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(array.array("h", [10000] * n).tobytes())
    _tail_fade(tmp, ms=120)

    def rms(start, dur):
        with wave.open(str(tmp), "rb") as w:
            a = array.array("h")
            a.frombytes(w.readframes(w.getnframes()))
        seg = a[int(start * rate): int((start + dur) * rate)]
        return math.sqrt(sum(x * x for x in seg) / len(seg)) if seg else 0.0

    assert rms(0.0, 0.2) > 5000          # 主体音量不变
    assert rms(0.47, 0.02) < 0.2 * rms(0.0, 0.2)   # 结尾明显收住


if __name__ == "__main__":
    for name, fn in sorted(list(globals().items())):
        if name.startswith("test_"):
            fn()
            print(f"  ✓ {name}")
    print("voice track 测试通过")
