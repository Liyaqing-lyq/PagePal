#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把「画面里被烧进中文文字」的旧成片重出成干净动画。

背景
----
英文绘本《Kung Fu Charlie》(output/cinema) 的 27 页动画里混进了白色黑边的
中文句子（"小明推着吸以准备在客厅里"）。根因是旧版 `videogen._prompt` 把
结构化的中文 `narrative_event` 拼进了 `Story beat:`，图生视频模型把这句中文
当成字幕直接画在画面中部；"No captions" 这类否定句对它无效，反而诱发文字。

修法
----
1. `videogen._prompt` 的「原画直通」分支不再拼任何事件文本；
2. `videogen._ascii_prompt` 做最后一道硬保险，提示词里出现汉字一律剔除；
3. 本脚本用 `keyframes/pNNN_orig.png`（原页/去水印页，天然干净）作首帧，
   重跑真实图生视频，然后重合成 final.mp4。

原书页底印刷的英文正文会原样保留（那是绘本内容，不是乱码）。

用法：
    python -m scripts.clean_english_video --book cinema --pages 4,10   # 先试两页
    python -m scripts.clean_english_video --book cinema                 # 全量
    python -m scripts.clean_english_video --book cinema --recompose-only
"""

import argparse
import os
import shutil
import sys
import time
import wave
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# 必须在导入 videogen 之前钉死：走「原画直通」分支，锁住印刷文字不许重画
os.environ["KEYFRAME_MODE"] = "original"

from backend.agents.generation import videogen, compose   # noqa: E402


def wav_seconds(path: Path) -> float:
    try:
        with wave.open(str(path), "rb") as w:
            return w.getnframes() / float(w.getframerate() or 16000)
    except Exception:
        return 0.0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--book", default="cinema")
    ap.add_argument("--pages", default="", help="只重出这几页，逗号分隔；留空=全部")
    ap.add_argument("--recompose-only", action="store_true",
                    help="不重生成片段，只用现有 clips 重合成成片")
    args = ap.parse_args()

    out = ROOT / "output" / args.book
    kf_dir, clip_dir, audio_dir = out / "keyframes", out / "clips", out / "audio"
    if not kf_dir.exists():
        raise SystemExit(f"找不到关键帧目录：{kf_dir}")

    only = {int(x) for x in args.pages.replace("，", ",").split(",")
            if x.strip().isdigit()}

    # 关键帧：优先原画直通版 *_orig.png，其次 *_a0.png
    frames = {}
    for kf in sorted(list(kf_dir.glob("p*_orig.png")) + list(kf_dir.glob("p*_a0.png"))):
        try:
            no = int(kf.stem[1:4])
        except ValueError:
            continue
        frames.setdefault(no, kf)

    if not args.recompose_only:
        items = []
        for no, kf in sorted(frames.items()):
            if only and no not in only:
                continue
            dur = wav_seconds(audio_dir / f"p{no:03d}.wav") or 6.0
            # shot 里故意不带 event / caption / scene：任何剧情文本都可能被
            # 模型画成字幕。只给时长，动作完全由 _prompt 的纯视觉描述决定。
            shot = {"duration_s": dur}
            items.append((SimpleNamespace(page_no=no), shot, kf))
        if not items:
            raise SystemExit("没有可重出的页")

        # 备份旧片段：新视频万一不如预期，可以逐页还原
        bak = clip_dir / ".prev_clean"
        bak.mkdir(exist_ok=True)
        for page, _, _ in items:
            src = clip_dir / f"p{page.page_no:03d}.mp4"
            if src.exists():
                shutil.copy2(src, bak / src.name)

        print(f"[{args.book}] 重出 {len(items)} 页干净图生视频 "
              f"（KEYFRAME_MODE=original，提示词零中文）…", flush=True)
        t0 = time.time()
        got = videogen.generate_batch(items, out, fallback="kenburns",
                                      log=lambda m: print("   ", m, flush=True))
        print(f"[{args.book}] 生成完成，耗时 {(time.time()-t0)/60:.1f} 分钟，"
              f"拿到 {len(got)} 个片段", flush=True)

    # 重合成：按音轨时长对齐，页间交叉淡化
    shots = []
    for no in sorted(frames):
        clip = clip_dir / f"p{no:03d}.mp4"
        wav = audio_dir / f"p{no:03d}.wav"
        if not clip.exists() or not wav.exists():
            continue
        dur = wav_seconds(wav)
        if dur <= 0:
            continue
        shots.append((SimpleNamespace(page_no=no), {"duration_s": dur}, clip, wav))
    if not shots:
        raise SystemExit("没有可合成的片段")
    final = compose.merge(shots, out, fade=True, transition="xfade")
    if not final or not Path(final).exists():
        raise SystemExit("成片合成失败")
    print(f"[{args.book}] 成片：{final.name}  "
          f"{Path(final).stat().st_size/1024/1024:.1f} MB / {len(shots)} 页", flush=True)

    try:
        from scripts.reindex_timestamps import fix_book
        print("   ", fix_book(args.book), flush=True)
    except Exception as e:
        print(f"   时间戳重算跳过：{e}", flush=True)


if __name__ == "__main__":
    main()
