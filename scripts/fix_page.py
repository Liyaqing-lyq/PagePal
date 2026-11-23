#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""单页返修：重画某一页的关键帧 → 重跑这一页的图生视频 → 整本重新合成。

用途：成片里某一页出现画面瑕疵（三条腿、多手指、道具悬空、构图跑偏），
不必整本重跑（既费钱又慢），只把这一页换掉再合成。

两阶段用法：

    # 阶段一：生成 4 版候选关键帧，拼成一张对比图供挑选（不动现有成片）
    ./.venv/Scripts/python.exe -m scripts.fix_page \
        --book book_e317cdf3 --page 7 --stage frame --count 4

    # 阶段二：选定第 2 版，替换该页、重跑该页 i2v、整本重合成
    ./.venv/Scripts/python.exe -m scripts.fix_page \
        --book book_e317cdf3 --page 7 --stage video --pick 2

阶段二只提交 1 段 i2v（成本 = 1 张图 + 1 段视频），其余页全部复用已有片段。
"""

import argparse
import json
import os
import shutil
import wave
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("KEYFRAME_MODE", "redraw")

import cv2
import numpy as np

from backend import config
from backend.agents.generation import compose, imagegen, videogen
from backend.agents.understanding import character_card


def wav_duration(path: Path) -> float:
    try:
        with wave.open(str(path)) as w:
            return w.getnframes() / float(w.getframerate() or 16000)
    except Exception:
        return 0.0


def load_items(book: str, out: Path, only_page: int = 0):
    """按 redraw_animate 的口径重建 (page, shot, audio, dur) 列表。"""
    src = config.OUTPUT_DIR / book
    cards = character_card.load_cards(book)
    segs_path = src / "structured" / "segments.json"
    caps = {}
    if segs_path.exists():
        caps = {s["page_no"]: s.get("caption", "")
                for s in json.loads(segs_path.read_text(encoding="utf-8"))}

    items = []
    for pj in sorted((src / "structured").glob("page_*.json")):
        d = json.loads(pj.read_text(encoding="utf-8"))
        no = int(d.get("page_no") or 0)
        if not no or (only_page and no != only_page):
            continue
        audio = src / "audio_fix" / f"p{no:03d}.wav"
        if not audio.exists():
            audio = src / "audio" / f"p{no:03d}.wav"
        if not audio.exists():
            print(f"  第{no}页缺音轨，跳过")
            continue
        dur = wav_duration(audio)
        page = SimpleNamespace(
            page_no=no,
            image_path=d.get("image_path") or "",
            ocr_text=d.get("ocr_text") or "",
            ocr_blocks=d.get("ocr_blocks") or [],
            image_regions=d.get("image_regions") or [],
            characters=d.get("characters") or [],
            scene=d.get("scene") or "",
            narrative_event=d.get("narrative_event") or "",
            vlm_description=d.get("vlm_description") or "",
            emotion=d.get("emotion") or "",
        )
        shot = {
            "page_no": no,
            "event": page.narrative_event or page.vlm_description,
            "narration": caps.get(no) or page.narrative_event,
            "lines": [],
            "camera": "推",
            "duration_s": dur,
        }
        items.append((page, shot, audio, dur))
    return items, cards


def stage_frame(items, cards, out: Path, count: int):
    """生成 count 版候选关键帧，拼对比图。不动现有产物。"""
    page, shot, _, _ = items[0]
    cand = out / "_candidates"
    cand.mkdir(parents=True, exist_ok=True)
    for f in cand.glob(f"p{page.page_no:03d}_v*.png"):
        f.unlink()

    made = []
    for i in range(1, count + 1):
        frame = imagegen.generate(page, shot, cards, out, prev_frame=None)
        if not frame or not Path(frame).exists():
            print(f"  第 {i} 版生成失败")
            continue
        dst = cand / f"p{page.page_no:03d}_v{i}.png"
        shutil.copyfile(frame, dst)
        made.append(dst)
        print(f"  第 {i} 版 -> {dst.name}")

    if not made:
        raise SystemExit("候选全部失败")

    thumbs = []
    for p in made:
        im = cv2.imread(str(p))
        im = cv2.resize(im, (420, 236))
        tag = p.stem.split("_")[-1]
        cv2.putText(im, tag, (10, 30), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (255, 255, 255), 3, cv2.LINE_AA)
        cv2.putText(im, tag, (10, 30), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 0, 0), 1, cv2.LINE_AA)
        thumbs.append(im)
    while len(thumbs) % 2:
        thumbs.append(np.full((236, 420, 3), 255, np.uint8))
    rows = [np.hstack(thumbs[i:i + 2]) for i in range(0, len(thumbs), 2)]
    sheet = cand / f"p{page.page_no:03d}_sheet.png"
    cv2.imwrite(str(sheet), np.vstack(rows))
    print(f"[fix] 候选对比图：{sheet}")
    print(f"[fix] 挑好后执行：--stage video --pick <版本号>")


def stage_video(items, cards, out: Path, page_no: int, pick: int):
    """用选定的候选替换该页关键帧 → 只重跑这一页 i2v → 整本重合成。"""
    page, shot, audio, dur = items[0]
    if page.page_no != page_no:
        raise SystemExit(f"页号不匹配：{page.page_no} != {page_no}")

    cand = out / "_candidates" / f"p{page_no:03d}_v{pick}.png"
    if not cand.exists():
        raise SystemExit(f"候选不存在：{cand}")

    kf_dir = out / "keyframes"
    kf_dir.mkdir(parents=True, exist_ok=True)
    target = kf_dir / f"p{page_no:03d}_redraw.png"
    shutil.copyfile(cand, target)
    print(f"[fix] 已替换第{page_no}页关键帧：{target.name}（来自 {cand.name}）")

    # 只重跑这一页的图生视频
    old_clip = out / "clips" / f"p{page_no:03d}.mp4"
    if old_clip.exists():
        shutil.copyfile(old_clip, out / "clips" / f"p{page_no:03d}.before.mp4")
    clips = videogen.generate_batch([(page, shot, target)], out,
                                    fallback="kenburns", log=print)
    if page_no not in clips:
        raise SystemExit("该页 i2v 失败，已保留旧片段备份（.before.mp4）")
    print(f"[fix] 第{page_no}页新片段：{clips[page_no]}")

    # 整本重合成：所有页复用已有 clips，只有这一页是新的
    all_items, _ = load_items(Path(out).name.replace("_redraw", ""), out)
    shots = []
    for p, s, a, d in all_items:
        clip = out / "clips" / f"p{p.page_no:03d}.mp4"
        if clip.exists():
            shots.append((SimpleNamespace(page_no=p.page_no), {"duration_s": d}, clip, a))
    if not shots:
        raise SystemExit("没有可用片段，无法合成")

    final = compose.merge(shots, out, transition="xfade")
    print("[fix] 成片:", final)
    if final and Path(final).exists():
        print("[fix] 大小: %.1f MB" % (Path(final).stat().st_size / 1024 / 1024))
        cap = cv2.VideoCapture(str(final))
        fps = cap.get(cv2.CAP_PROP_FPS)
        n = cap.get(cv2.CAP_PROP_FRAME_COUNT)
        w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        cap.release()
        print(f"[fix] 规格: {w}x{h} / {fps:.0f}fps / {n / fps:.2f}s / {len(shots)} 段")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--book", required=True, help="output 下的原书目录名")
    ap.add_argument("--out", default="", help="成片目录，默认 <book>_redraw")
    ap.add_argument("--page", type=int, required=True, help="要返修的页号")
    ap.add_argument("--stage", choices=["frame", "video"], required=True)
    ap.add_argument("--count", type=int, default=4, help="frame 阶段生成几版候选")
    ap.add_argument("--pick", type=int, default=1, help="video 阶段用第几版候选")
    args = ap.parse_args()

    out = Path(args.out) if args.out else config.OUTPUT_DIR / (args.book + "_redraw")
    if not out.exists():
        raise SystemExit(f"目录不存在：{out}")

    items, cards = load_items(args.book, out, only_page=args.page)
    if not items:
        raise SystemExit(f"第{args.page}页没有可用的结构化数据或音轨")

    if args.stage == "frame":
        stage_frame(items, cards, out, args.count)
    else:
        stage_video(items, cards, out, args.page, args.pick)


if __name__ == "__main__":
    main()
