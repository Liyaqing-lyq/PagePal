#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""方案 2：每个镜头出 N 张候选关键帧，拼成对比图供人工挑。

产出（都在 output/<book>_redraw/ 下）：
  _candidates/<clip_key>_v1..vN.png   候选原图
  _candidates/<clip_key>_sheet.png    该镜头 2x2 对比图
  contact_sheet.png                   全书总览（一行一个镜头，N 张缩略并排）
  picks.json                          挑选表，把数字改成想要的版本号

挑完直接出片：
  ./.venv/Scripts/python.exe -m scripts.redraw_animate --book <book> \
      --picks output/<book>_redraw/picks.json
"""

import argparse
import json
import os
import re
import shutil
import time
from pathlib import Path

# ref：以原页插画区域为参考重新绘制，画面内容由提示词决定（能改动作/表情）。
# img2img 试过：普通页会把积木重绘成砖块、多格教学页画成"一个人出现好几次"，
# 反而更差，已不作为默认；需要时用 KEYFRAME_MODE=img2img 显式开启。
os.environ.setdefault("KEYFRAME_MODE", "ref")
os.environ["PAGEPAL_CANDIDATE"] = "1"   # 候选模式：每张只出一次，不自动验收重画

from backend import config
from backend.agents.generation import imagegen, shot_plan
from scripts import harmonize as hm
from scripts.redraw_animate import prepare

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:
    Image = None


def _font(size=22):
    for p in ("C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/simhei.ttf",
              "/System/Library/Fonts/PingFang.ttc"):
        try:
            return ImageFont.truetype(p, size)
        except Exception:
            continue
    return ImageFont.load_default()


def _thumb(path: Path, size):
    im = Image.open(path).convert("RGB")
    im.thumbnail(size, Image.LANCZOS)
    canvas = Image.new("RGB", size, (245, 245, 245))
    canvas.paste(im, ((size[0] - im.width) // 2, (size[1] - im.height) // 2))
    return canvas


def make_sheet(book_dir: Path, clip_key: str, label: str, files, count: int):
    """单个镜头的 2x2 对比图。"""
    cell = (420, 236)
    cols = 2
    rows = (count + cols - 1) // cols
    sheet = Image.new("RGB", (cell[0] * cols, 40 + cell[1] * rows), (255, 255, 255))
    d = ImageDraw.Draw(sheet)
    d.text((12, 8), f"{clip_key}  {label}", fill=(20, 20, 20), font=_font(22))
    for i, f in enumerate(files):
        im = _thumb(f, cell)
        x, y = (i % cols) * cell[0], 40 + (i // cols) * cell[1]
        sheet.paste(im, (x, y))
        d.text((x + 10, y + 8), f"v{i + 1}", fill=(255, 255, 255), font=_font(26))
        d.text((x + 11, y + 9), f"v{i + 1}", fill=(0, 0, 0), font=_font(26))
    out = book_dir / "_candidates" / f"{clip_key}_sheet.png"
    sheet.save(out)
    return out


def make_contact(book_dir: Path, rows, count: int):
    """全书总览：一行一个镜头，N 张候选并排，左侧写镜头名与说明。"""
    tw, th = (300, 169)
    label_w, head = 250, 44
    w = label_w + tw * count
    h = head + (th + 8) * len(rows)
    sheet = Image.new("RGB", (w, h), (250, 250, 250))
    d = ImageDraw.Draw(sheet)
    d.text((14, 10), "每页挑一张：把 picks.json 里对应镜头的数字改成 v1/v2/v3/v4",
           fill=(20, 20, 20), font=_font(20))
    for r, (key, label, files) in enumerate(rows):
        y = head + r * (th + 8)
        d.text((12, y + th // 2 - 14), key, fill=(15, 15, 15), font=_font(24))
        d.text((12, y + th // 2 + 14), label[:14], fill=(110, 110, 110), font=_font(16))
        for i, f in enumerate(files):
            x = label_w + i * tw
            sheet.paste(_thumb(f, (tw, th)), (x, y))
            d.text((x + 8, y + 6), f"v{i + 1}", fill=(255, 255, 255), font=_font(20))
            d.text((x + 9, y + 7), f"v{i + 1}", fill=(0, 0, 0), font=_font(20))
        d.line((0, y + th + 4, w, y + th + 4), fill=(220, 220, 220), width=1)
    out = book_dir / "contact_sheet.png"
    sheet.save(out)
    return out


def _all_rows(cand: Path, expanded) -> list:
    """总览要覆盖全书，而不是只画本次 --pages 处理的那几页。

    否则跑 `--pages 9,10` 会得到一张只有两格的"全书总览"，看起来像其它页全没图。
    直接从 _candidates 目录扫已存在的候选，label 优先用本次镜头表里的说明。
    """
    labels = {it["clip_key"]: it["label"] for it in expanded}
    groups = {}
    for f in sorted(cand.glob("*_v*.png")):
        m = re.match(r"^(p\d{3}[ab]?)_v(\d+)\.png$", f.name)
        if not m:
            continue
        groups.setdefault(m.group(1), []).append((int(m.group(2)), f))
    rows = []
    for key in sorted(groups, key=lambda k: (int(k[1:4]), k[4:])):
        files = [f for _, f in sorted(groups[key])]
        rows.append((key, labels.get(key, ""), files))
    return rows


def stage_frames(book: str, out: Path, only, count: int, resume: bool, sleep: float,
                 do_harmonize: bool = True):
    expanded, cards, out = prepare(book, out, only, False, split_shots=True)
    cand = out / "_candidates"
    cand.mkdir(parents=True, exist_ok=True)
    ref = hm._default_ref(out) if do_harmonize else None
    if do_harmonize and not ref:
        print("[pick] 找不到风格基准图，跳过色调对齐")

    picks = {}
    rows = []
    for it in expanded:
        key = it["clip_key"]
        files = []
        for i in range(1, count + 1):
            dst = cand / f"{key}_v{i}.png"
            if resume and dst.exists() and dst.stat().st_size > 0:
                print(f"[pick] {key} v{i} 已存在，复用")
                files.append(dst)
                continue
            frame = imagegen.generate(it["page"], it["shot"], cards, out,
                                      prev_frame=None,
                                      plan_override=it["plan"],
                                      key_prefix=key,
                                      ref_side=it["ref_side"],
                                      ref_box=it.get("ref_box"))
            if not frame or not Path(frame).exists() or "_fb" in Path(frame).name:
                # _fb = 限流兜底出来的纯文生图，人物/画风不可信，当失败处理
                print(f"[pick] {key} v{i} 生成失败（{'兜底文生图，弃用' if frame and '_fb' in Path(frame).name else '无产物'}）")
                # 多半是上游 IPM 限流，下一张前先歇一会儿，别接着撞窗口
                time.sleep(max(sleep, 20))
                continue
            shutil.copyfile(frame, dst)
            raw = cand / "_raw" / dst.name
            raw.parent.mkdir(parents=True, exist_ok=True)
            if not raw.exists():
                shutil.copyfile(dst, raw)     # 保留未调色的原图，便于回溯
            if ref and ref.exists():
                # 统一色调：让所有候选向同一张基准图靠拢，避免"这页扁平那页水彩"
                hm.harmonize(dst, ref, dst)
            files.append(dst)
            print(f"[pick] {key} v{i} -> {dst.name}")
            if sleep:
                time.sleep(sleep)
        if not files:
            print(f"[pick] {key} 无候选，跳过")
            continue
        picks[key] = 1
        rows.append((key, it["label"], files))
        make_sheet(out, key, it["label"], files, count)

    if Image is None:
        print("[pick] 缺 Pillow，跳过总览图")
    else:
        all_rows = _all_rows(cand, expanded)
        cols = max([len(f) for _, _, f in all_rows] or [count])
        print("[pick] 全书总览:", make_contact(out, all_rows, min(4, cols)))
    p = out / "picks.json"
    # 已有挑选表要保留用户改过的数字：小样本试跑后再跑全本时，
    # 只补上新镜头，不把已经挑好的页重置回 1。
    old = {}
    if p.exists():
        try:
            old = json.loads(p.read_text(encoding="utf-8")) or {}
        except Exception:
            old = {}
    merged = {k: old.get(k, picks[k]) for k in picks}
    for k, v in old.items():
        merged.setdefault(k, v)
    p.write_text(json.dumps(merged, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[pick] 挑选表: {p}（共 {len(merged)} 个镜头，未挑的默认 1）")
    print("[pick] 改完数字后执行： -m scripts.redraw_animate --book %s --picks %s"
          % (book, p))


def stage_apply(out: Path, picks_path: Path):
    if not picks_path.exists():
        raise SystemExit(f"挑选表不存在：{picks_path}")
    picks = json.loads(picks_path.read_text(encoding="utf-8"))
    applied = shot_plan.apply_picks(out, picks)
    (out / "picks_applied.json").write_text(
        json.dumps({k: str(v) for k, v in applied.items()}, ensure_ascii=False, indent=1),
        encoding="utf-8")
    print(f"[pick] 已应用 {len(applied)} 个镜头")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--book", required=True)
    ap.add_argument("--out", default="")
    ap.add_argument("--pages", default="", help="只出这几页的候选，如 7")
    ap.add_argument("--count", type=int, default=4)
    ap.add_argument("--resume", action="store_true", help="跳过已生成的候选")
    ap.add_argument("--sleep", type=float, default=2.0, help="每张之间的间隔秒数，防限流")
    ap.add_argument("--no-harmonize", action="store_true",
                    help="不对候选做统一色调（默认会向第2页基准图对齐）")
    ap.add_argument("--stage", choices=["frames", "apply"], default="frames")
    ap.add_argument("--picks", default="", help="apply 阶段的挑选表路径")
    args = ap.parse_args()

    out = Path(args.out) if args.out else config.OUTPUT_DIR / (args.book + "_redraw")
    if not out.exists() and args.stage == "apply":
        raise SystemExit(f"目录不存在：{out}")
    only = {int(x) for x in args.pages.replace("，", ",").split(",")
            if x.strip().isdigit()}
    if args.stage == "frames":
        stage_frames(args.book, out, only, args.count, args.resume, args.sleep,
                     do_harmonize=not args.no_harmonize)
    else:
        stage_apply(out, Path(args.picks) if args.picks else out / "picks.json")


if __name__ == "__main__":
    main()
