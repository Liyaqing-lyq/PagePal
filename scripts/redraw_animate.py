#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""用已有产物把一本书重出成「AI 重新绘制」的动画成片（不取插画任何像素）。

链路：文字/分镜/角色卡 → 纯文生图重绘每页画面（无底图）→ 真图生视频
      → 按原配音时长合成。不重跑 OCR/VLM/TTS，不碰原插画像素。

    ./.venv/Scripts/python.exe -m scripts.redraw_animate --book book_e317cdf3
    ./.venv/Scripts/python.exe -m scripts.redraw_animate --book <book> --pages 2 --no-video   # 只重绘试片
    ./.venv/Scripts/python.exe -m scripts.redraw_animate --book <book> --resume             # 复用已有片段

与 scripts/reanimate.py 的区别：reanimate 是"从原插画画角色层"（layered），
本脚本是"让 AI 按文字重新画整页"（redraw + i2v）。用户明确要后者。
"""

import argparse
import json
import os
import wave
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("KEYFRAME_MODE", "redraw")

from backend import config
from backend.agents.generation import compose, imagegen, videogen
from backend.agents.understanding import character_card


def wav_duration(path: Path) -> float:
    try:
        with wave.open(str(path)) as w:
            return w.getnframes() / float(w.getframerate() or 16000)
    except Exception:
        return 0.0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--book", required=True, help="output 下的书目录名")
    ap.add_argument("--out", default="", help="输出目录，默认 <book>_redraw")
    ap.add_argument("--pages", default="", help="只处理这几页，逗号分隔，如 1,4")
    ap.add_argument("--keep-cover", action="store_true",
                    help="保留第 1 页（默认跳过：PDF 首屏通常是封面/版权页，只有书名和社标）")
    ap.add_argument("--no-video", action="store_true", help="只重绘关键帧，不跑图生视频")
    ap.add_argument("--no-final", action="store_true", help="不出合成成片")
    ap.add_argument("--resume", action="store_true", help="复用已存在的重绘帧/片段")
    args = ap.parse_args()

    only = {int(x) for x in args.pages.replace("，", ",").split(",") if x.strip().isdigit()}
    src = config.OUTPUT_DIR / args.book
    out = Path(args.out) if args.out else config.OUTPUT_DIR / (args.book + "_redraw")
    out.mkdir(parents=True, exist_ok=True)

    pages_json = sorted((src / "structured").glob("page_*.json"))
    if not pages_json:
        raise SystemExit(f"找不到结构化产物：{src / 'structured'}")

    cards = character_card.load_cards(args.book)
    segs_path = src / "structured" / "segments.json"
    caps = {}
    if segs_path.exists():
        caps = {s["page_no"]: s.get("caption", "")
                for s in json.loads(segs_path.read_text(encoding="utf-8"))}

    items, meta = [], []
    first_no = min((int(json.loads(p.read_text(encoding="utf-8")).get("page_no") or 0)
                    for p in pages_json), default=0)
    for pj in pages_json:
        d = json.loads(pj.read_text(encoding="utf-8"))
        no = int(d.get("page_no") or 0)
        if not no:
            continue
        if only and no not in only:
            continue
        # PDF 首页通常是封面：只有书名、出版社、作者，没有情节。做成动画很奇怪，
        # 且封面上的大标题会被 i2v 拿去改字。与 cutout 版保持一致，默认跳过。
        if not args.keep_cover and not only and no == first_no:
            print(f"  第{no}页是封面/首页，跳过（--keep-cover 可保留）")
            continue
        audio = src / "audio_fix" / f"p{no:03d}.wav"
        if not audio.exists():
            audio = src / "audio" / f"p{no:03d}.wav"
        if not audio.exists():
            print(f"  第{no}页缺音轨，跳过")
            continue
        dur = wav_duration(audio)
        if dur <= 0:
            print(f"  第{no}页音轨时长为 0，跳过")
            continue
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

    if not items:
        raise SystemExit("没有可处理的页（缺音轨或筛选为空）")

    print(f"[redraw] {args.book}: {len(items)} 页 → {out}"
          f"（KEYFRAME_MODE={os.environ.get('KEYFRAME_MODE')}）")

    # 1) 纯文生图重绘（无底图）
    keyframes = {}
    kf_dir = out / "keyframes"
    kf_dir.mkdir(parents=True, exist_ok=True)
    for page, shot, audio, dur in items:
        target = kf_dir / f"p{page.page_no:03d}_redraw.png"
        if args.resume and target.exists() and target.stat().st_size > 0:
            keyframes[page.page_no] = target
            print(f"[redraw] 第{page.page_no}页复用已重绘关键帧")
            continue
        frame = imagegen.generate(page, shot, cards, out, prev_frame=None)
        if frame and Path(frame).exists():
            try:
                Path(frame).replace(target)
            except Exception:
                target = Path(frame)
            keyframes[page.page_no] = target
            print(f"[redraw] 第{page.page_no}页重绘完成：{target.name}")
        else:
            print(f"[redraw] 第{page.page_no}页重绘失败，跳过")
    if not keyframes:
        raise SystemExit("没有任何页面重绘成功")

    if args.no_video:
        print(f"[redraw] 只重绘：{len(keyframes)} 页关键帧在 {kf_dir}")
        return

    # 2) 真图生视频（整本一次提交、并行等待）
    vid_items = []
    for page, shot, audio, dur in items:
        if page.page_no in keyframes:
            vid_items.append((page, shot, keyframes[page.page_no]))
    clips = videogen.generate_batch(vid_items, out, fallback="kenburns", log=print)
    if not clips:
        raise SystemExit("图生视频全部失败")

    if args.no_final:
        print("[redraw] 只出片段：", ", ".join(f"p{n:03d}" for n in sorted(clips)))
        return

    # 3) 按原配音时长合成
    shots = []
    for page, shot, audio, dur in items:
        clip = clips.get(page.page_no)
        if clip:
            shots.append((SimpleNamespace(page_no=page.page_no),
                          {"duration_s": dur}, clip, audio))
    if not shots:
        raise SystemExit("没有可合成的片段")
    final = compose.merge(shots, out, transition="xfade")
    print("[redraw] 成片:", final)
    if final and Path(final).exists():
        print("[redraw] 大小: %.1f MB" % (Path(final).stat().st_size / 1024 / 1024))


if __name__ == "__main__":
    main()
