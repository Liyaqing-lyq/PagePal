#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""用已有产物把一本书重出成「分层动画」成片，零 API 成本。

典型用途：系统接入分层动画之前生成的旧书，或欠费/网络抖动后想换个动效重出，
不必重新上传 PDF、不必重跑 OCR/VLM/TTS、不花一分钱。

    ./.venv/Scripts/python.exe -m scripts.reanimate --book book_e317cdf3

依赖产物：structured/page_0NN.json（区域数据）、pages_edit/（去水印页）、
          audio_fix/ 或 audio/（旁白音轨）。输出 <book>_anim/final.mp4。
"""

import argparse
import json
import wave
from pathlib import Path
from types import SimpleNamespace

from backend import config
from backend.agents.generation import animator, compose


def wav_duration(path: Path) -> float:
    try:
        with wave.open(str(path)) as w:
            return w.getnframes() / float(w.getframerate() or 16000)
    except Exception:
        return 0.0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--book", required=True, help="output 下的书目录名")
    ap.add_argument("--out", default="", help="输出目录，默认 <book>_anim")
    ap.add_argument("--pages", default="", help="只重出这几页，逗号分隔，如 1,4,7")
    ap.add_argument("--no-final", action="store_true", help="只出单页片段，不合成长片")
    ap.add_argument("--resume", action="store_true",
                    help="复用输出目录里已存在的片段，只补没出的页")
    args = ap.parse_args()

    only = {int(x) for x in args.pages.replace("，", ",").split(",") if x.strip().isdigit()}

    src = config.OUTPUT_DIR / args.book
    out = Path(args.out) if args.out else config.OUTPUT_DIR / (args.book + "_anim")
    out.mkdir(parents=True, exist_ok=True)

    edits = sorted((src / "pages_edit").glob("page*.png"))
    if not edits:
        raise SystemExit(f"找不到去水印页：{src / 'pages_edit'}")

    items, meta = [], []
    for e in edits:
        no = int(e.stem.replace("page", ""))
        if only and no not in only:
            continue
        sj = src / "structured" / f"page_{no:03d}.json"
        d = json.loads(sj.read_text(encoding="utf-8")) if sj.exists() else {}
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
            image_path=d.get("image_path") or str(e),
            ocr_text=d.get("ocr_text") or "",
            ocr_blocks=d.get("ocr_blocks") or [],
            image_regions=d.get("image_regions") or [],
            characters=d.get("characters") or [],
            scene=d.get("scene") or "",
            narrative_event=d.get("narrative_event") or "",
            emotion=d.get("emotion") or "",
        )
        items.append((page, {"duration_s": dur}, e))
        meta.append((no, audio, dur))

    print(f"[reanimate] {args.book}: {len(items)} 页，输出到 {out}")
    clips = animator.generate_batch(items, out, log=print, resume=args.resume)
    if args.no_final:
        print("[reanimate] 只出片段：", ", ".join(f"p{n:03d}" for n in sorted(clips)))
        return
    shots = [(SimpleNamespace(page_no=no), {"duration_s": dur}, clips[no], audio)
             for (no, audio, dur) in meta if no in clips]
    if not shots:
        raise SystemExit("没有任何片段生成成功")
    final = compose.merge(shots, out, transition="xfade")
    print("[reanimate] 动画成片:", final)
    if final and Path(final).exists():
        print("[reanimate] 大小: %.1f MB" % (Path(final).stat().st_size / 1024 / 1024))


if __name__ == "__main__":
    main()
