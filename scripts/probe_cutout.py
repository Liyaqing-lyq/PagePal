#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""抠图调试工具：输出「原页 | 背景板 | sprite 贴棋盘格」三联图，用于目检 alpha 质量。

用法：
    ./.venv/Scripts/python.exe -m scripts.probe_cutout --book book_e317cdf3 --pages 2,8
"""

import argparse
import json
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import cv2  # noqa: E402

from backend.agents.generation import director, sprites  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--book", required=True)
    ap.add_argument("--pages", default="2,8")
    ap.add_argument("--out", default="output/_check/cut")
    args = ap.parse_args()

    src = Path("output") / args.book
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    pages = [int(x) for x in args.pages.split(",") if x.strip()]
    for n in pages:
        cand = [src / "pages_edit" / f"page{n:03d}.png",
                src / "pages" / f"page{n:03d}.png"]
        img_path = next((p for p in cand if p.exists()), None)
        if img_path is None:
            print(f"[probe] page {n} 找不到页图")
            continue
        im = sprites.imread(img_path)
        sj = src / "structured" / f"page_{n:03d}.json"
        d = json.loads(sj.read_text(encoding="utf-8"))
        page = SimpleNamespace(
            page_no=n, image_path=d.get("image_path", ""),
            ocr_text=d.get("ocr_text", ""), ocr_blocks=d.get("ocr_blocks") or [],
            image_regions=d.get("image_regions") or [],
            characters=d.get("characters") or [], scene=d.get("scene"),
            narrative_event=d.get("narrative_event"))
        ph, pw = im.shape[:2]
        bands = director.text_bands(page, pw, ph)
        sp = sprites.extract_sprites(
            im, page.image_regions, bands, max_sprites=3,
            expected_chars=len(d.get("characters") or []) or 2,
            char_names=d.get("characters") or [])
        plate = sprites.clean_plate(im, sp)
        sheet = sprites.debug_sheet(im, sp, plate)
        target = out / f"p{n:03d}_sheet.png"
        cv2.imwrite(str(target), sheet)
        print(f"[probe] page {n}: {len(sp)} sprites -> {target}")
        for s in sp:
            print(f"         {s.name:8s} {s.kind:9s} score={s.score:.2f} size={s.size}")


if __name__ == "__main__":
    main()
