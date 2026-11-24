#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""画面比例守卫：让动画片段的画幅比例恒等于原书页图。

背景
----
图生视频上游会把竖版原页（863x1276）非等比拉伸成 1280x720 输出，
人物被横向拉宽、上下被裁切。旧版 videogen 下载后原样保存，于是同一本书
里混了「竖版正常」与「横版拉宽」两种画面（cinema 里 17 页中招）。

物品检索 / 点击热点 / 文字高亮只是叠在画面上的透明层，绝不改动像素比例；
画面比例只由原书页图决定。本脚本把跑偏的片段非等比还原回原页比例，
videogen 在下载 i2v 结果后也会自动调用，防止以后重跑再出现。

用法：
    python -m scripts.fix_aspect_ratio --book cinema --check    # 只报告
    python -m scripts.fix_aspect_ratio --book cinema            # 修复并备份
    python -m scripts.fix_aspect_ratio --book cinema --all-books
"""

import argparse
import shutil
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PIL import Image  # noqa: E402
from backend.services.media import restore_clip_aspect, video_size  # noqa: E402

TOLERANCE = 0.05          # 画幅比例偏离原页超过 5% 视为被拉宽


def page_image(out: Path, no: int) -> Path | None:
    """优先用已擦水印的 pages_edit，其次原页 pages，再次关键帧。"""
    for sub, name in (("pages_edit", f"page{no:03d}.png"),
                      ("pages", f"page{no:03d}.png"),
                      ("keyframes", f"p{no:03d}_orig.png")):
        p = out / sub / name
        if p.exists():
            return p
    return None


def scan(out: Path):
    """返回 (原页比例, 目标画幅, [需修复片段], [比例正常片段])。"""
    clips = sorted((out / "clips").glob("p*.mp4"))
    clips = [p for p in clips if ".aspect" not in p.name and ".clean" not in p.name]
    if not clips:
        return None, None, [], []

    ref = None
    for p in (out / "pages_edit").glob("page*.png"):
        with Image.open(p) as im:
            ref = im.size
        break
    if ref is None:
        for p in (out / "pages").glob("page*.png"):
            with Image.open(p) as im:
                ref = im.size
            break
    if ref is None:
        return None, None, [], []     # 没有原页图就无法判定，交给调用方跳过

    ref_ratio = ref[0] / ref[1]
    good, bad, good_sizes = [], [], []
    for c in clips:
        size = video_size(c)
        if not size:
            continue
        ratio = size[0] / size[1]
        if abs(ratio - ref_ratio) / ref_ratio >= TOLERANCE:
            bad.append((c, size, ratio))
        else:
            good.append(c)
            good_sizes.append(size)
    # 目标画幅取「书内比例正常的片段」里最常见的那个，保证全书统一
    target = Counter(good_sizes).most_common(1)[0][0] if good_sizes else None
    return ref_ratio, target, bad, good


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--book", default="cinema")
    ap.add_argument("--check", action="store_true", help="只报告，不改文件")
    ap.add_argument("--all-books", action="store_true")
    args = ap.parse_args()
    # --all-books 只做只读体检：横版跨页绘本的片段常被统一到 16:9 画布，
    # 仅凭画幅比例无法区分「内容被拉宽」与「等比居中 + 补边」，
    # 批量自动改写有误伤风险。要修某本书请显式 --book 指定。
    if args.all_books:
        args.check = True

    books = ([p for p in (ROOT / "output").iterdir()
              if p.is_dir() and (p / "clips").exists()]
             if args.all_books else [ROOT / "output" / args.book])

    for out in books:
        if not out.exists():
            print(f"[{out.name}] 目录不存在，跳过")
            continue
        ref_ratio, target, bad, good = scan(out)
        if ref_ratio is None:
            print(f"[{out.name}] 没有片段或缺少原书页图，跳过")
            continue
        print(f"[{out.name}] 原页比例 {ref_ratio:.4f} | 正常片段 {len(good)} 页 | "
              f"被拉宽 {len(bad)} 页 | 目标画幅 {target}")
        if not bad:
            print("  比例全部正确，无需修复")
            continue
        for c, size, ratio in bad:
            print(f"  {c.name}: {size[0]}x{size[1]} (比例 {ratio:.4f}) -> {target}")
        if args.check:
            continue
        if not target:
            print("  找不到可作为目标的正常片段，跳过（避免瞎猜尺寸）")
            continue

        bak = out / ".bak_wide" / "clips"
        bak.mkdir(parents=True, exist_ok=True)
        ok = 0
        for c, _, _ in bad:
            dst = bak / c.name
            if not dst.exists():
                shutil.copy2(c, dst)
            if restore_clip_aspect(c, _page_ref(out, c), target_wh=target):
                ok += 1
                print(f"  {c.name}: 已还原为 {target[0]}x{target[1]}")
            else:
                print(f"  {c.name}: 修复失败（原文件已备份在 {bak}）")
        print(f"[{out.name}] 完成 {ok}/{len(bad)} 页；原片段备份在 {bak}")


def _page_ref(out: Path, clip: Path):
    """按片段名 pNNN.mp4 找对应原页尺寸。"""
    no = int(clip.stem[1:])
    p = page_image(out, no)
    if p:
        with Image.open(p) as im:
            return im.size
    return (863, 1276)


if __name__ == "__main__":
    main()
