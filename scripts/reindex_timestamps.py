"""修复已有书的分段时标：按 audio/pNNN.wav 的真实时长重算 t_start / t_end。

背景：早期 segments.json 里的时标是按分镜"计划时长"（通常 6s）累加的，
与实际配音无关，点"出处"跳转就会落到别的页。本脚本不重新生成任何内容，
只重算时间轴并回写 segments.json 与索引缓存。

用法：
    python scripts/reindex_timestamps.py            # 全部书
    python scripts/reindex_timestamps.py book_i2v_full
"""

import json
import sys
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
AUDIO_FADE = 0.3   # 与 compose 的 acrossfade 保持一致


def wav_seconds(p: Path) -> float:
    try:
        with wave.open(str(p)) as w:
            return w.getnframes() / float(w.getframerate() or 1)
    except Exception:
        return 0.0


def fix_book(bid: str) -> str:
    out = ROOT / "output" / bid
    segp = out / "structured" / "segments.json"
    if not segp.exists():
        return "无 segments.json"
    segs = json.loads(segp.read_text(encoding="utf-8"))
    if not isinstance(segs, list):
        return "格式不是列表"

    t, changed = 0.0, 0
    for s in segs:
        pno = s.get("page_no")
        dur = wav_seconds(out / "audio" / f"p{pno:03d}.wav")
        if dur <= 0:
            dur = max(float(s.get("t_end", 0)) - float(s.get("t_start", 0)), 6.0)
        old = (s.get("t_start"), s.get("t_end"))
        s["t_start"], s["t_end"] = round(max(t, 0.0), 2), round(max(t, 0.0) + dur, 2)
        if old != (s["t_start"], s["t_end"]):
            changed += 1
        t = max(t, 0.0) + dur - AUDIO_FADE

    segp.write_text(json.dumps(segs, ensure_ascii=False, indent=1), encoding="utf-8")
    total = round(max((s["t_end"] for s in segs), default=0.0), 2)
    return f"{changed}/{len(segs)} 段时标已修正，时间轴总长 {total}s"


def main():
    shelf = json.loads((ROOT / "data" / "bookshelf.json").read_text(encoding="utf-8"))
    ids = [b["book_id"] for b in shelf.get("books", [])]
    if len(sys.argv) > 1:
        ids = [sys.argv[1]]
    for bid in ids:
        print(f"{bid}: {fix_book(bid)}")


if __name__ == "__main__":
    main()
