#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""零成本补救：拿已去水印的页图 + 已有配音，重出一版成片。

用途：赛题 PDF 每页都带斜向水印，线上导入时又赶上硅基流动余额归零，
图生视频全部 402 降级成静态 Ken Burns，观感就是「一张截图」。这个脚本
不调任何付费接口：

  1. 用外部已去水印的页图目录替换原页（默认沿用 jimu_tower/pages_edit）；
  2. 抹掉 Qwen-Image-Edit 自带的「AI 生成」角标；
  3. 跳过封面/版权页（纯文字页做成视频没有意义，还带书名水印）；
  4. 画面按 16:9 做「模糊背景 + 原页完整居中 + 缓慢推近」，不再横向拉伸；
  5. 音轨直接从已有 merged/pNNN.mp4 里抽，时长对齐。

用法：
  python -m scripts.repair_book --book book_e317cdf3 \
      --edit-dir output/jimu_tower/pages_edit --skip 1
"""

import argparse
import json
import subprocess
import wave
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from PIL import Image

from backend import config
from backend.agents.generation import compose
from backend.services.media import ffmpeg_available, ffmpeg_exe


def erase_ai_mark(src: Path, dst: Path) -> Path:
    """抹掉右下角浅灰的「AI 生成」水印。

    角标是固定叠在右下角的浅灰文字，底色基本是浅米白，所以取该区域
    的中位色、把明显偏离中位色的像素填回中位色即可，不会糊掉隔壁画面。
    """
    img = Image.open(src).convert("RGB")
    arr = np.array(img)
    h, w = arr.shape[:2]
    y0, x0 = int(h * 0.86), int(w * 0.86)
    roi = arr[y0:h, x0:w]
    med = np.median(roi.reshape(-1, 3), axis=0)
    diff = np.abs(roi.astype(np.int16) - med.astype(np.int16)).sum(axis=2)
    roi[diff > 18] = med.astype(np.uint8)
    arr[y0:h, x0:w] = roi
    dst.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(arr).save(dst)
    return dst


def kb_clip(frame: Path, target: Path, duration: float) -> bool:
    """16:9 构图：模糊背景铺满 + 原页完整居中 + 缓慢推近。

    原来的 kenburns 直接 zoompan 到 1280x720，2:1 的跨页图会被横向压扁
    11%，看起来「整页贴上去」。改成先补齐画布再推，人物比例才正常。
    """
    fps = 25
    frames = max(int(duration * fps), 1)
    zoom_step = 0.10 / frames
    vf = (
        "split=2[bg][fg];"
        "[bg]scale=1280:720:force_original_aspect_ratio=increase,"
        "crop=1280:720,gblur=sigma=26[base];"
        "[fg]scale=1280:-2[page];"
        "[base][page]overlay=(W-w)/2:(H-h)/2,"
        "scale=1600:-2,"
        f"zoompan=z='min(zoom+{zoom_step:.6f},1.10)':"
        "x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
        f"d={frames}:s=1280x720:fps={fps},format=yuv420p"
    )
    cmd = [ffmpeg_exe(), "-y", "-loop", "1", "-i", str(frame),
           "-t", f"{duration:.3f}", "-vf", vf,
           "-c:v", "libx264", "-preset", "fast", "-pix_fmt", "yuv420p",
           str(target)]
    r = subprocess.run(cmd, capture_output=True)
    if r.returncode != 0:
        print(f"  [x] ffmpeg 失败: {r.stderr.decode('utf-8', 'ignore')[-300:]}")
        return False
    return True


def extract_audio(src_mp4: Path, dst_wav: Path) -> bool:
    dst_wav.parent.mkdir(parents=True, exist_ok=True)
    cmd = [ffmpeg_exe(), "-y", "-i", str(src_mp4), "-vn",
           "-ac", "1", "-ar", "16000", str(dst_wav)]
    return subprocess.run(cmd, capture_output=True).returncode == 0


def wav_duration(path: Path) -> float:
    try:
        with wave.open(str(path)) as w:
            return w.getnframes() / float(w.getframerate() or 16000)
    except Exception:
        return 0.0


def _load_meta(out_dir: Path) -> dict:
    """读 structured/page_*.json 与 bible.json，供重建索引时填 caption/画面描述。"""
    meta = {}
    for p in (out_dir / "structured").glob("page_*.json"):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            meta[int(d.get("page_no") or 0)] = d
        except Exception:
            continue
    events = {}
    bible = out_dir / "bible.json"
    if bible.exists():
        try:
            for item in json.loads(bible.read_text(encoding="utf-8")).get("timeline", []):
                events[int(item.get("page_no") or 0)] = item.get("event") or ""
        except Exception:
            pass
    return {"meta": meta, "events": events}


def rebuild_index(book_id: str, out_dir: Path, shots) -> int:
    """按新成片重算段级时间轴。

    补救后成片少了一页封面，旧的 segments.json 仍是 12 段，翻页和
    「找一找」会整体错位一页；这里按真实音轨重新切段并落盘。
    """
    from backend.index.video_index import VideoIndex

    idx = VideoIndex()
    segs = idx.segments_from_composition(book_id, out_dir / "final.mp4", shots)
    idx.rebuild(book_id, segs)
    return len(segs)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--book", required=True, help="output 下的 book_id")
    ap.add_argument("--edit-dir", required=True, help="已去水印的页图目录")
    ap.add_argument("--skip", type=int, nargs="*", default=[], help="要跳过的页号（封面等）")
    ap.add_argument("--suffix", default="_clean", help="输出成片后缀")
    args = ap.parse_args()

    if not ffmpeg_available():
        raise SystemExit("ffmpeg 不可用")

    out_dir = config.OUTPUT_DIR / args.book
    edit_dir = Path(args.edit_dir)
    if not out_dir.is_dir():
        raise SystemExit(f"没有这个 book: {out_dir}")
    if not edit_dir.is_dir():
        raise SystemExit(f"没有去水印目录: {edit_dir}")

    pages_dir = out_dir / "pages"
    total = len(sorted(pages_dir.glob("page*.png")))
    edits = sorted(edit_dir.glob("page*.png"))
    meta = _load_meta(out_dir)
    print(f"[repair] {args.book}: 原 {total} 页，去水印版 {len(edits)} 页，跳过 {args.skip}")

    shots = []
    for page_no in range(1, total + 1):
        if page_no in args.skip:
            print(f"  第{page_no}页：跳过（封面/版权页）")
            continue
        merged = out_dir / "merged" / f"p{page_no:03d}.mp4"
        if not merged.exists():
            print(f"  第{page_no}页：缺 merged 片段，跳过")
            continue
        # 序号对齐：跳过封面后，第 n 页对应去水印目录的第 n-1 张
        idx = page_no - (1 if 1 in args.skip else 0) - 1
        if idx < 0 or idx >= len(edits):
            print(f"  第{page_no}页：去水印页不足，跳过")
            continue
        # 输出文件名沿用「原页码」，否则阅读界面按 page{no} 取图会整体错一页
        clean = erase_ai_mark(edits[idx],
                              out_dir / "pages_edit" / f"page{page_no:03d}.png")
        audio = out_dir / "audio_fix" / f"p{page_no:03d}.wav"
        # 音轨抽过一次就复用：merged/ 会被 _mux 覆盖，重复抽会拿到二次编码的劣化音
        if not (audio.exists() and wav_duration(audio) > 0.5):
            if not extract_audio(merged, audio):
                print(f"  第{page_no}页：抽音轨失败，跳过")
                continue
        dur = wav_duration(audio)
        if dur < 0.5:
            print(f"  第{page_no}页：音轨过短（{dur:.2f}s），跳过")
            continue
        clip = out_dir / "clips_fix" / f"p{page_no:03d}.mp4"
        clip.parent.mkdir(parents=True, exist_ok=True)
        if not kb_clip(clean, clip, dur):
            continue
        info = meta["meta"].get(page_no, {})
        event = (meta["events"].get(page_no)
                 or info.get("narrative_event") or info.get("vlm_description") or "")
        # 配音只念原书正文，不写系统自编的人物对话（用户 2026-11-24）。
        # 旧逻辑把 OCR 每一行都当一条"角色台词"塞进 lines，结果同一句原文
        # 被念两遍；narration 也不再用 LLM 概括的 event。
        page_text = (info.get("ocr_text") or event or "").strip()
        page_obj = SimpleNamespace(
            page_no=page_no, image_path=str(clean),
            vlm_description=info.get("vlm_description") or "",
            characters=info.get("characters") or [],
        )
        shots.append((page_obj,
                      {"duration_s": dur, "narration": page_text, "lines": []},
                      clip, audio))
        print(f"  第{page_no}页：{dur:.2f}s 完成（{clean.name}）")

    if not shots:
        raise SystemExit("没有可合成的页")

    # merge 固定写到 out_dir/final.mp4，先备份原件再覆盖
    original = out_dir / "final.mp4"
    if original.exists():
        backup = out_dir / f"final_before{args.suffix}.mp4"
        if not backup.exists():
            original.replace(backup)
            print(f"[repair] 原成片备份为 {backup.name}")
    final = compose.merge(shots, out_dir, transition="xfade")
    print(f"[repair] 完成: {final}")
    n = rebuild_index(args.book, out_dir, shots)
    print(f"[repair] 段级索引已重建: {n} 段（时间轴按真实音轨重算）")


if __name__ == "__main__":
    main()
