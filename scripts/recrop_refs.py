"""只重裁角色参考图，不重新识别、不花钱。

背景：早期的 bbox 解析把"宽高"当成"角点"，裁到画布外的地方被 PIL 涂成纯黑，
参考图下半截是黑块；图生图以参考图为底，重绘就把黑块一起画进了关键帧
（红气球三页的画面底部那条黑色星空带就是这么来的）。

用法：
    python scripts/recrop_refs.py test_balloon
    python scripts/recrop_refs.py test_balloon test_raindrop
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PIL import Image                                     # noqa: E402
from backend import config                                # noqa: E402
from backend.agents.understanding import character_card    # noqa: E402
from backend.schemas import PageData                      # noqa: E402


def black_ratio(path: Path) -> float:
    try:
        im = Image.open(path).convert("L")
    except Exception:
        return 0.0
    px = list(im.getdata())
    return sum(1 for v in px if v < 20) / max(len(px), 1)


def load_pages(bid: str):
    return [PageData(**json.loads(f.read_text(encoding="utf-8")))
            for f in sorted((config.OUTPUT_DIR / bid / "structured").glob("page_*.json"))]


def recrop(bid: str) -> str:
    out = config.OUTPUT_DIR / bid / "cards"
    if not out.exists():
        return "无 cards 目录，跳过"
    before = {p.name: black_ratio(p) for p in out.glob("ref_*.jpg")}
    pages = load_pages(bid)
    if not pages:
        return "无 structured/page_*.json，跳过"
    character_card._crop_regions(bid, pages, out)
    rows, still_bad = [], []
    for p in sorted(out.glob("ref_*.jpg")):
        after = black_ratio(p)
        rows.append(f"{p.name} {before.get(p.name, 0):.0%}→{after:.0%}")
        if after > 0.25:
            still_bad.append(p.name)
    return ("重裁完成：" + "，".join(rows) +
            (f"；仍有黑块 {still_bad}" if still_bad else "；全部干净"))


def main():
    ids = [a for a in sys.argv[1:] if not a.startswith("--")]
    if not ids:
        print("用法: python scripts/recrop_refs.py <book_id> [book_id...]")
        return
    for bid in ids:
        print(f"=== {bid} ===")
        print(recrop(bid))


if __name__ == "__main__":
    main()
