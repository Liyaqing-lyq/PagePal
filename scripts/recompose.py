"""只重合成、不重新生成：用已有的 clips/ + audio/ 重出 final.mp4。

用途：合成规则调整后（比如画幅补齐、转场时长），不必重新跑理解与生成，
省掉全部模型调用，几秒钟就能让老书也用上新规则。

用法：
    python scripts/recompose.py                # 全部书
    python scripts/recompose.py book_i2v_full  # 指定一本
"""

import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.agents.generation import compose      # noqa: E402


def recompose(bid: str) -> str:
    out = ROOT / "output" / bid
    clips, audio = out / "clips", out / "audio"
    if not clips.exists():
        return "无 clips，跳过"
    pages = sorted(clips.glob("p*.mp4"))
    if not pages:
        return "无片段，跳过"

    shots = []
    for clip in pages:
        try:
            pno = int(clip.stem[1:])
        except ValueError:
            continue
        wav = audio / f"p{pno:03d}.wav"
        if not wav.exists():
            continue
        shots.append((SimpleNamespace(page_no=pno), {"duration_s": 6}, clip, wav))

    if not shots:
        return "无可用片段+配音"
    final = compose.merge(shots, out, fade=True, transition="xfade")
    return f"重合成完成 → {final.name if final else '失败'}"


def main():
    import json
    shelf = json.loads((ROOT / "data" / "bookshelf.json").read_text(encoding="utf-8"))
    ids = [b["book_id"] for b in shelf.get("books", [])]
    if len(sys.argv) > 1:
        ids = [sys.argv[1]]
    for bid in ids:
        print(f"{bid}: {recompose(bid)}")


if __name__ == "__main__":
    main()
