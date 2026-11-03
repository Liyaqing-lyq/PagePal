"""重配音脚本：不动画面，只重做"分镜文本 -> 配音 -> 合成 -> 索引"。

用途：
  - 调整语速/音色后，用已有视频片段重新出一版成片（不重跑昂贵的图生视频）
  - 旁白过长导致画面循环多遍时，重新生成更短的分镜文本

用法：
    python scripts/rerender_audio.py book_i2v_full
    python scripts/rerender_audio.py book_i2v_full --no-regen   # 复用旧分镜，只重配音

副作用：覆盖 output/<book>/audio/p*.wav、merged/p*.mp4、final.mp4，并重建段级索引。
"""

import argparse
import json
import sys
import time
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.schemas import PageData                       # noqa: E402
from backend.agents.generation import compose, storyboard  # noqa: E402
from backend.agents.generation import voice                # noqa: E402
from backend.agents.understanding import storybook         # noqa: E402
from backend.index.video_index import get_index            # noqa: E402


def duration_of(path: Path) -> float:
    try:
        with wave.open(str(path)) as w:
            return w.getnframes() / float(w.getframerate() or 16000)
    except Exception:
        return 0.0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("book_id")
    ap.add_argument("--no-regen", action="store_true",
                    help="复用结构化里已存的旧分镜，不再调 LLM")
    args = ap.parse_args()

    out = ROOT / "output" / args.book_id
    struct = out / "structured"
    page_files = sorted(struct.glob("page_*.json"))
    if not page_files:
        print("找不到结构化产物：", struct)
        return 1

    bible = storybook.load(args.book_id)
    shots, segments = [], []
    for f in page_files:
        page = PageData(**json.loads(f.read_text(encoding="utf-8")))
        cache = struct / f"shot_{int(page.page_no):03d}.json"
        shot = None
        if args.no_regen and cache.exists():          # 复用旧分镜，不再调 LLM
            try:
                shot = json.loads(cache.read_text(encoding="utf-8"))
            except Exception:
                shot = None
        if not shot:
            shot = storyboard.make_shot(page, bible)
            cache.write_text(json.dumps(shot, ensure_ascii=False, indent=1),
                             encoding="utf-8")
        shot["page_no"] = page.page_no
        audio = voice.render(shot, out)
        clip = out / "clips" / f"p{page.page_no:03d}.mp4"
        if not clip.exists():
            clip = out / "merged" / f"p{page.page_no:03d}.mp4"
        d = duration_of(audio)
        print(f"  第{page.page_no}页 旁白 {d:.1f}s | {shot.get('narration','')[:38]}")
        shots.append((page, shot, clip if clip.exists() else None, audio))

    final = compose.merge(shots, out)
    print("成片:", final, f"{final.stat().st_size // 1024}KB" if final else "")

    # 重建段级索引（caption 变了，检索必须跟着更新）
    idx = get_index()
    segs = idx.segments_from_composition(args.book_id, final, shots)
    idx.rebuild(args.book_id, segs)
    print(f"索引重建：{len(segs)} 段")
    return 0


if __name__ == "__main__":
    t0 = time.time()
    rc = main()
    print(f"耗时 {time.time() - t0:.1f}s")
    sys.exit(rc or 0)
