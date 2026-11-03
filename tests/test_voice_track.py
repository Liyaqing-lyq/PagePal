"""音轨编排回归测试：旁白与台词的分工、顺序、音效位置、尾部淡出。

对应用户反馈的两类听感问题：
1) "第一页说的东西不对" —— 旁白念一遍、台词又念一遍，且顺序讲反；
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
                                             SEG_GAP, LINE_GAP)


def _texts(seq):
    return [(k, p if isinstance(p, str) else p["text"]) for k, p in seq]


def test_line_replaces_echoed_clause_in_place():
    narr = "夜里，小熊阿吉拍拍小床。<SFX>叮铃</SFX>小床变成月亮船！阿吉坐好，出发啦！"
    lines = [{"role": "narrator", "text": "夜里，阿吉拍拍小床。", "emotion": "gentle"},
             {"role": "小熊阿吉", "text": "小床，变月亮船！", "emotion": "excited"}]
    got = _texts(_plan_track(narr, lines))
    # 剧情顺序不能反：先拍拍小床，再叮铃，再变月亮船，最后出发
    assert got == [("line", "夜里，阿吉拍拍小床"),
                   ("sfx", "叮铃"),
                   ("line", "小床，变月亮船！"),
                   ("narr", "阿吉坐好，出发啦！")], got


def test_unrelated_line_kept_at_end():
    narr = "月亮船漂过银河，一群星星鱼围过来。"
    lines = [{"role": "星星鱼", "text": "小熊小熊，你好呀！", "emotion": "happy"}]
    got = _texts(_plan_track(narr, lines))
    assert got[0][0] == "narr" and got[-1] == ("line", "小熊小熊，你好呀！")


def test_sfx_always_preserved():
    narr = "天亮了。<SFX>鸟叫</SFX>阿吉起床了。"
    got = _texts(_plan_track(narr, []))
    assert ("sfx", "鸟叫") in got


def test_gaps_are_positive():
    """无缝相接会让尾音被下一句吞掉，必须留呼吸。"""
    assert SEG_GAP >= 0.2 and LINE_GAP >= 0.3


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
