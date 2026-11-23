#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""实例拆分诊断：判断一页里能否把"每个角色"拆成独立前景。

输出四联图（原页 | 全页前景 | 肤色种子 | 连通域着色）+ 每块统计。
目的：回答"一框多角色"到底靠连通域能不能拆开，还是必须上分水岭。

用法：
    ./.venv/Scripts/python.exe -m scripts.probe_instances --book book_e317cdf3 --pages 2,8
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import cv2  # noqa: E402
import numpy as np  # noqa: E402


def imread(path):
    data = np.fromfile(str(path), dtype=np.uint8)
    return cv2.imdecode(data, cv2.IMREAD_COLOR) if data.size else None


def skin_mask(bgr: np.ndarray) -> np.ndarray:
    """水彩肤色：偏粉/橙、中高亮度。返回 0/255。"""
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    m1 = cv2.inRange(hsv, (0, 28, 90), (26, 200, 255))
    m2 = cv2.inRange(hsv, (158, 22, 90), (180, 205, 255))
    m = cv2.bitwise_or(m1, m2)
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8), iterations=2)
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((13, 13), np.uint8), iterations=2)
    return m


def hair_mask(bgr: np.ndarray) -> np.ndarray:
    """深色块（黑发）——卡通角色最稳的头部锚点。"""
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    m = cv2.inRange(hsv, (0, 0, 0), (180, 255, 80))
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8), iterations=1)
    return m


def page_fg(bgr: np.ndarray, iters: int = 3) -> np.ndarray:
    """整页 GrabCut：中心 60% 作 probable FG，四周一圈强背景。"""
    h, w = bgr.shape[:2]
    mask = np.full((h, w), cv2.GC_PR_BGD, np.uint8)
    mx, my = int(w * 0.06), int(h * 0.06)
    mask[my:h - my, mx:w - mx] = cv2.GC_PR_FGD
    e = max(2, min(w, h) // 80)
    mask[:e, :] = cv2.GC_BGD
    mask[h - e:, :] = cv2.GC_BGD
    mask[:, :e] = cv2.GC_BGD
    mask[:, w - e:] = cv2.GC_BGD
    bgd = np.zeros((1, 65), np.float64)
    fgd = np.zeros((1, 65), np.float64)
    small = cv2.resize(bgr, (w // 2, h // 2), interpolation=cv2.INTER_AREA)
    m2 = cv2.resize(mask, (w // 2, h // 2), interpolation=cv2.INTER_NEAREST)
    cv2.grabCut(small, m2, None, bgd, fgd, iters, cv2.GC_INIT_WITH_MASK)
    fg = np.isin(m2, (cv2.GC_FGD, cv2.GC_PR_FGD)).astype(np.uint8) * 255
    fg = cv2.resize(fg, (w, h), interpolation=cv2.INTER_NEAREST)
    fg = cv2.morphologyEx(fg, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8), iterations=1)
    fg = cv2.morphologyEx(fg, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8), iterations=2)
    return fg


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--book", required=True)
    ap.add_argument("--pages", default="2,8")
    ap.add_argument("--out", default="output/_check/inst")
    args = ap.parse_args()

    src = Path("output") / args.book
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    for n in [int(x) for x in args.pages.split(",") if x.strip()]:
        cand = [src / "pages_edit" / f"page{n:03d}.png",
                src / "pages" / f"page{n:03d}.png"]
        p = next((c for c in cand if c.exists()), None)
        if p is None:
            print(f"[inst] page {n} 缺页图"); continue
        im = imread(p)
        h, w = im.shape[:2]
        fg = page_fg(im)
        sk = skin_mask(im)
        hr = hair_mask(im)

        cnt, labels, stats, cent = cv2.connectedComponentsWithStats(fg, 8)
        blobs = []
        for i in range(1, cnt):
            area = stats[i, cv2.CC_STAT_AREA]
            if area < h * w * 0.004:
                continue
            x, y, bw, bh = (stats[i, cv2.CC_STAT_LEFT], stats[i, cv2.CC_STAT_TOP],
                            stats[i, cv2.CC_STAT_WIDTH], stats[i, cv2.CC_STAT_HEIGHT])
            sub = (labels[y:y + bh, x:x + bw] == i)
            skr = float((sk[y:y + bh, x:x + bw][sub] > 0).mean())
            hrr = float((hr[y:y + bh, x:x + bw][sub] > 0).mean())
            blobs.append((i, area, (x, y, bw, bh), skr, hrr,
                          bh / max(bw, 1), float(cent[i][0]), float(cent[i][1])))
        blobs.sort(key=lambda b: -b[1])

        # 着色可视
        rng = np.random.default_rng(7)
        color = np.zeros_like(im)
        for j, b in enumerate(blobs):
            color[labels == b[0]] = rng.integers(60, 255, 3).tolist()
        vis_fg = cv2.addWeighted(im, 0.35, color, 0.65, 0)
        vis_skin = im.copy(); vis_skin[sk > 0] = (0, 0, 255)
        vis_hair = im.copy(); vis_hair[hr > 0] = (255, 0, 0)

        row = np.hstack([im, vis_fg, vis_skin, vis_hair])
        sheet = out / f"p{n:03d}_inst.png"
        cv2.imwrite(str(sheet), cv2.resize(row, (row.shape[1] // 3, row.shape[0] // 3),
                                           interpolation=cv2.INTER_AREA))
        print(f"=== page {n} ({w}x{h}) 连通域 {len(blobs)} 块 -> {sheet}")
        for b in blobs[:8]:
            i, area, (x, y, bw, bh), skr, hrr, ar, cx, cy = b
            print(f"   blob{i} area={area:6d}({area/(h*w)*100:4.1f}%) "
                  f"box=({x},{y},{bw}x{bh}) h/w={ar:4.2f} 肤色={skr:4.1%} 深色={hrr:4.1%}")


if __name__ == "__main__":
    main()
