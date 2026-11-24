#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把一组关键帧的色调对齐到同一张「风格基准图」，解决页间画风不统一。

为什么需要单独一层：
实测 Qwen-Image-Edit 与 Kolors img2img 都会**跟着参考图的局部画风走**——
第 7 页原页左幅是室内平涂、右幅是草地水彩，于是同一页拆出来的两个镜头
一个被画成扁平矢量、一个被画成水彩。换模型也解决不了，因为差异来自原页本身。

这个模块只做一件事：把所有候选的 LAB 色彩分布拉向同一张基准图
（默认用已通过验收的第 2 页关键帧）。不改构图、不改人物、不改动作，
只统一色温、明度与饱和度，让整本看起来是同一个插画师画的。

    ./.venv/Scripts/python.exe -m scripts.harmonize \
        --src output/<book>_redraw/_candidates --ref output/<book>_redraw/keyframes/p002_redraw.png
"""

import argparse
import shutil
from pathlib import Path

import cv2
import numpy as np

_MEAN_W = 0.55       # 色相/饱和度对齐强度
_L_W = 0.40          # 明度只做轻度对齐，避免整本发灰或发白
_MAX_SHIFT = 10.0    # a/b 通道单次最大平移量，防止整体色相翻转


def harmonize(src_path: Path, ref_path: Path, dst_path: Path,
              mean_w: float = _MEAN_W, l_w: float = _L_W) -> bool:
    """把 src 的色调向 ref 靠拢，写到 dst。返回是否成功。

    早期版本对 a/b 也做「均值+方差」全量迁移，结果是**纯色背景 + 高饱和主体**
    的镜头的整体色相被推走：实测第 9 页右镜头（白底上的浅黄小狗）调完直接
    变成荧光绿，等于把一张合格的图改废了。

    现在分两步，且按饱和度加权：
    - L：轻度均值+方差对齐，统一明度；
    - a/b：只做**限幅均值平移**（不再缩放方差），并且主体（高饱和像素）
      几乎不动，只把背景的纸色/色温拉齐。要统一的是"纸面底子"，不是角色。
    """
    src = cv2.imread(str(src_path))
    ref = cv2.imread(str(ref_path))
    if src is None or ref is None:
        return False
    ref = cv2.resize(ref, (src.shape[1], src.shape[0]), interpolation=cv2.INTER_AREA)

    s = cv2.cvtColor(src, cv2.COLOR_BGR2LAB).astype(np.float32)
    r = cv2.cvtColor(ref, cv2.COLOR_BGR2LAB).astype(np.float32)

    # 饱和度越高越是"主体"，权重越低；背景（低饱和）才需要被拉齐
    sat = np.sqrt(s[:, :, 1] ** 2 + s[:, :, 2] ** 2)
    w_map = 1.0 - np.clip(sat / 55.0, 0.0, 1.0)

    sm, ss = float(s[:, :, 0].mean()), float(s[:, :, 0].std()) + 1e-6
    rm, rs = float(r[:, :, 0].mean()), float(r[:, :, 0].std()) + 1e-6
    aligned = (s[:, :, 0] - sm) / ss * rs + rm
    s[:, :, 0] = (1.0 - l_w) * s[:, :, 0] + l_w * aligned

    for i in (1, 2):
        shift = float(np.clip(float(r[:, :, i].mean()) - float(s[:, :, i].mean()),
                              -_MAX_SHIFT, _MAX_SHIFT))
        s[:, :, i] += mean_w * shift * w_map

    out = cv2.cvtColor(np.clip(s, 0, 255).astype(np.uint8), cv2.COLOR_LAB2BGR)
    Path(dst_path).parent.mkdir(parents=True, exist_ok=True)
    return bool(cv2.imwrite(str(dst_path), out))


def harmonize_dir(src_dir: Path, ref: Path, dst_dir: Path = None,
                  mean_w: float = _MEAN_W, l_w: float = _L_W,
                  pattern: str = "*.png") -> int:
    """目录批量对齐。dst_dir 为空时原地覆盖（先备份到 _harmonize_bak）。"""
    dst_dir = Path(dst_dir) if dst_dir else Path(src_dir)
    files = sorted(Path(src_dir).glob(pattern))
    ok = 0
    for f in files:
        dst = dst_dir / f.name
        if dst_dir == Path(src_dir):
            bak = Path(src_dir) / "_harmonize_bak" / f.name
            bak.parent.mkdir(parents=True, exist_ok=True)
            if not bak.exists():
                shutil.copyfile(f, bak)
        if harmonize(f, ref, dst, mean_w, l_w):
            ok += 1
    print(f"[harmonize] {ok}/{len(files)} 张已对齐到 {Path(ref).name}")
    return ok


def _default_ref(book_dir: Path) -> Path:
    """默认基准：锁定过的风格基准图优先。

    _style_ref.png 是人工认可的定版画风，必须在重跑单页（会覆盖 pNNN_redraw.png）
    时保持不变，否则调色基准被污染，后面所有页都会跟着漂。
    """
    for name in ("_style_ref.png", "p002_redraw.png", "p003_redraw.png", "p004_redraw.png"):
        p = Path(book_dir) / "keyframes" / name
        if p.exists():
            return p
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True, help="待对齐的图片或目录")
    ap.add_argument("--ref", default="", help="风格基准图，默认 <book>/keyframes/p002_redraw.png")
    ap.add_argument("--dst", default="", help="输出目录，默认原地覆盖（自动备份）")
    ap.add_argument("--mean", type=float, default=_MEAN_W)
    ap.add_argument("--light", type=float, default=_L_W)
    args = ap.parse_args()

    src = Path(args.src)
    ref = Path(args.ref) if args.ref else _default_ref(src.parent if src.is_dir() else src.parent.parent)
    if not ref or not ref.exists():
        raise SystemExit("找不到风格基准图，请用 --ref 指定")
    if src.is_dir():
        harmonize_dir(src, ref, Path(args.dst) if args.dst else None, args.mean, args.light)
    else:
        dst = Path(args.dst) / src.name if args.dst else src
        print("[harmonize]", harmonize(src, ref, dst, args.mean, args.light), dst)


if __name__ == "__main__":
    main()
