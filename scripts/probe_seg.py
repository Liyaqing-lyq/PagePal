"""验证「人形语义分割」能否把角色从绘本页里单独分出来。

与 sprites.py 的 GrabCut 不同：GrabCut 只分"前景/背景"，
U2Net 系列是学习过"什么是一整个人"的显著性/人形分割网络。
这一步决定 cutout 路线能不能继续往下走。

用法：
    python -m scripts.probe_seg --book book_e317cdf3 --page 2
    python -m scripts.probe_seg --book book_e317cdf3 --page 2 --model models/u2net_human_seg.onnx
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)


def segment(onnx_path: Path, bgr: np.ndarray, size: int = 320) -> np.ndarray:
    """返回与输入同尺寸的 0~1 前景概率图。"""
    import onnxruntime as ort

    sess = ort.InferenceSession(str(onnx_path),
                                providers=["CPUExecutionProvider"])
    name = sess.get_inputs()[0].name

    rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
    small = cv2.resize(rgb, (size, size), interpolation=cv2.INTER_AREA)
    x = small.astype(np.float32) / 255.0
    x = (x - MEAN) / STD
    x = np.transpose(x, (2, 0, 1))[None]

    outs = sess.run(None, {name: x})
    out = outs[0][0][0]                        # U2Net 主输出 d0
    lo, hi = float(out.min()), float(out.max())
    if lo < -0.01 or hi > 1.01:                # logits 型输出 → min-max 拉到 0~1
        out = (out - lo) / (hi - lo + 1e-8)
    # 已是 0~1 概率图：不要再归一化，否则少数极值会把整体压平
    return cv2.resize(out, (bgr.shape[1], bgr.shape[0]),
                      interpolation=cv2.INTER_LINEAR)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--book", required=True)
    ap.add_argument("--page", type=int, required=True)
    ap.add_argument("--model", default="models/u2netp.onnx")
    ap.add_argument("--out", default="output/_check/seg")
    ap.add_argument("--thr", type=float, default=0.5)
    args = ap.parse_args()

    root = Path(__file__).resolve().parents[1]
    img_path = root / "output" / args.book / "pages_edit" / f"page{args.page:03d}.png"
    if not img_path.exists():
        img_path = root / "output" / args.book / "pages" / f"page{args.page:03d}.png"
    im = cv2.imread(str(img_path))
    if im is None:
        raise SystemExit(f"读不到页图：{img_path}")

    prob = segment(root / args.model, im)
    mask = (prob > args.thr).astype(np.uint8) * 255

    # 只保留够大的连通块，去掉零星噪点
    n, lab, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
    keep = np.zeros_like(mask)
    for i in range(1, n):
        if stats[i, cv2.CC_STAT_AREA] >= im.shape[0] * im.shape[1] * 0.006:
            keep[lab == i] = 255
    keep = cv2.morphologyEx(keep, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))

    out_dir = root / args.out
    out_dir.mkdir(parents=True, exist_ok=True)

    # 棋盘格看透明区
    cell = 20
    h, w = mask.shape
    cb = np.zeros((h, w, 3), np.uint8)
    for yy in range(0, h, cell):
        for xx in range(0, w, cell):
            cb[yy:yy + cell, xx:xx + cell] = 200 if ((xx // cell + yy // cell) % 2) else 240
    a = (keep.astype(np.float32) / 255)[..., None]
    cut = (im.astype(np.float32) * a + cb.astype(np.float32) * (1 - a)).astype(np.uint8)

    heat = cv2.applyColorMap(np.clip(prob * 255, 0, 255).astype(np.uint8),
                             cv2.COLORMAP_JET)
    sheet = np.hstack([im, heat, cut])
    sh, sw = sheet.shape[:2]
    sheet = cv2.resize(sheet, (1800, int(sh * 1800 / sw)),
                       interpolation=cv2.INTER_AREA)
    tag = Path(args.model).stem
    dst = out_dir / f"p{args.page:03d}_{tag}.png"
    cv2.imwrite(str(dst), sheet)

    print(f"[probe_seg] {tag} p{args.page}: 前景占比 {keep.mean() / 255:.3f} "
          f"-> {dst}")
    print(f"[probe_seg] 概率分布 p10={np.percentile(prob, 10):.3f} "
          f"p50={np.percentile(prob, 50):.3f} p90={np.percentile(prob, 90):.3f}")


if __name__ == "__main__":
    main()
