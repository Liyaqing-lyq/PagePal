"""只重绘关键帧（画面），不动配音与视频。

用在两种场合：
- 参考图裁坏了（带黑块/文字），重绘结果跟着坏 → 修好参考图后重画一遍；
- 想换画风或加强"手牵着气球"这类接触关系约束时。

旁白沿用现有 segments.json 的 caption，所以重画后字幕、问答索引都不变，
只需要再把视频重跑一遍（scripts/revideo.py --force）并重合成。

用法：
    python scripts/regen_keyframes.py test_balloon
    python scripts/regen_keyframes.py test_balloon --no-chain   # 不以上一页为参考
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PIL import Image                                       # noqa: E402
from backend import config                                  # noqa: E402
from backend.agents.understanding import character_card      # noqa: E402
from backend.agents.generation import imagegen               # noqa: E402
from backend.schemas import PageData                        # noqa: E402


def black_bottom(path: Path) -> float:
    """画面下部 30% 的纯黑占比——用来判定有没有"黑带"。"""
    try:
        im = Image.open(path).convert("L")
    except Exception:
        return 0.0
    w, h = im.size
    strip = im.crop((0, int(h * 0.7), w, h))
    px = list(strip.getdata())
    return sum(1 for v in px if v < 20) / max(len(px), 1)


def load_pages(bid: str):
    return [PageData(**json.loads(f.read_text(encoding="utf-8")))
            for f in sorted((config.OUTPUT_DIR / bid / "structured").glob("page_*.json"))]


def load_captions(bid: str) -> dict:
    p = config.OUTPUT_DIR / bid / "structured" / "segments.json"
    if not p.exists():
        return {}
    return {s["page_no"]: s.get("caption", "") for s in json.loads(p.read_text(encoding="utf-8"))}


def regen(bid: str, chain: bool = True, only=None) -> str:
    out = config.OUTPUT_DIR / bid
    pages = load_pages(bid)
    if not pages:
        return "无 structured/page_*.json，跳过"
    if only:
        pages = [p for p in pages if p.page_no in only]
    cards = character_card.load_cards(bid)
    caps = load_captions(bid)

    kept = out / "keyframes_bak"
    kept.mkdir(exist_ok=True)
    rows, prev = [], None
    if only and chain:
        # 只重画其中几页时，用前一页已经画好的关键帧接上"连戏"，别从零开始
        first = min(p.page_no for p in pages)
        seed = out / "keyframes" / f"p{first - 1:03d}_a0.png"
        if first > 1 and seed.exists():
            prev = seed
    for page in pages:
        src = out / "keyframes" / f"p{page.page_no:03d}_a0.png"
        if src.exists():
            (kept / src.name).write_bytes(src.read_bytes())
        shot = {"page_no": page.page_no,
                "event": page.narrative_event or page.vlm_description,
                "narration": caps.get(page.page_no) or page.narrative_event,
                "lines": [], "camera": "推"}
        frame = imagegen.generate(page, shot, cards, out,
                                  prev_frame=prev if chain else None)
        if not frame:
            rows.append(f"P{page.page_no} 失败（保留旧图）")
            continue
        rows.append(f"P{page.page_no} 黑带 {black_bottom(src) if src.exists() else 0:.0%}"
                    f"→{black_bottom(Path(frame)):.0%}")
        prev = Path(frame)
    return "重绘完成：" + "；".join(rows)


def main():
    ids = [a for a in sys.argv[1:] if not a.startswith("--")]
    chain = "--no-chain" not in sys.argv
    only = None
    for i, a in enumerate(sys.argv):
        if a == "--only" and i + 1 < len(sys.argv):
            only = {int(x) for x in sys.argv[i + 1].split(",") if x.strip()}
            ids = [x for x in ids if x != sys.argv[i + 1]]
    if not ids:
        print("用法: python scripts/regen_keyframes.py [--no-chain] [--only 1,3] <book_id> [...]")
        return
    for bid in ids:
        print(f"=== {bid} ===")
        print(regen(bid, chain=chain, only=only))


if __name__ == "__main__":
    main()
