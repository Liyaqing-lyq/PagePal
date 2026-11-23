"""修复已有书的分段时标：按 audio/pNNN.wav 的真实时长重算 t_start / t_end。

背景：早期 segments.json 里的时标是按分镜"计划时长"（通常 6s）累加的，
与实际配音无关，点"出处"跳转就会落到别的页。本脚本不重新生成任何内容，
只重算时间轴并回写 segments.json 与索引缓存。

用法：
    python scripts/reindex_timestamps.py            # 全部书
    python scripts/reindex_timestamps.py book_i2v_full
"""

import json
import re
import subprocess
import sys
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

AUDIO_FADE = 0.3   # 交叉淡化时的重叠基准，实际以成片反推为准


def _media_seconds(p: Path) -> float:
    """读视频/音频真实时长（ffmpeg -i 的 Duration 行）。"""
    if not Path(p).exists():
        return 0.0
    try:
        from backend.services.media import ffmpeg_exe
        out = subprocess.run([ffmpeg_exe(), "-i", str(p)],
                             capture_output=True, text=True, timeout=60).stderr
        m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", out)
        if m:
            return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    except Exception:
        pass
    return 0.0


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

    # 每页在成片里真正的长度取 merged 段的时长；没有 merged 才退回音轨时长。
    durs = []
    for s in segs:
        pno = s.get("page_no")
        merged = out / "merged" / f"p{pno:03d}.mp4"
        dur = _media_seconds(merged) or wav_seconds(out / "audio" / f"p{pno:03d}.wav")
        if dur <= 0:
            dur = max(float(s.get("t_end", 0)) - float(s.get("t_start", 0)), 6.0)
        durs.append(dur)

    # 转场有两套实现：xfade 交叉淡化会重叠，黑场兜底是硬拼、不重叠。
    # 用「各段之和 - 成片实际长度」反推真实重叠量，两套都对得上，
    # 不用再靠 AUDIO_FADE 猜（猜错 27 页就差 8 秒，跳页会落到别的页）。
    total_seg = sum(durs)
    final = _media_seconds(out / "final.mp4")
    n = len(durs)
    if final > 0 and n > 1 and total_seg > final:
        overlap = (total_seg - final) / (n - 1)
    else:
        overlap = 0.0

    t, changed = 0.0, 0
    for s, dur in zip(segs, durs):
        old = (s.get("t_start"), s.get("t_end"))
        s["t_start"], s["t_end"] = round(max(t, 0.0), 2), round(max(t, 0.0) + dur, 2)
        if old != (s["t_start"], s["t_end"]):
            changed += 1
        t = max(t, 0.0) + dur - overlap

    segp.write_text(json.dumps(segs, ensure_ascii=False, indent=1), encoding="utf-8")
    total = round(max((s["t_end"] for s in segs), default=0.0), 2)
    return (f"{changed}/{len(segs)} 段时标已修正，时间轴总长 {total}s，"
            f"转场重叠 {overlap:.2f}s，成片 {final:.2f}s")


def main():
    shelf = json.loads((ROOT / "data" / "bookshelf.json").read_text(encoding="utf-8"))
    ids = [b["book_id"] for b in shelf.get("books", [])]
    if len(sys.argv) > 1:
        ids = [sys.argv[1]]
    for bid in ids:
        print(f"{bid}: {fix_book(bid)}")


if __name__ == "__main__":
    main()
