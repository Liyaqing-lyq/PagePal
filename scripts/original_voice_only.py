#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""成片配音只保留书中原文：重录音轨 + 重合成非交互成片。

背景（用户 2026-11-25）
----------------------
两部成片现役音轨是 11-22 旧链路产物，念的是 LLM 自编的「剧情描述 +
人物对白」（英文 p01 原文只有 "Kung Fu"，却念 "Two pictures hang on the
wall. Charlie smiles at them."；中文 p008 还串进了「看小虫子」）。这些自造
语音把每页撑到 8~12 秒，英文 250.82s + 中文 93.06s = 344s，远超赛题
「5 分钟以内演示视频」的时限。

本脚本做三件事（不改动画面像素）：
1. 按 data/original_text/<book>.json 的逐页原文重配音轨；
   - 有原文的页：只念原文（英文 edge-tts 英文音色 / 中文云端 TTS）；
   - 无原文的纯插画页：短静音占位（>1.2s 保证 xfade 转场不退化），
     不朗读任何自造剧情、描述、人物对白。
2. 用现有干净画面片段按新音轨时长重合成 final.mp4 与 merged/。
3. 清空段级索引里残留的「自造人物对白转写」，并重建时间戳。

用法：
    python -m scripts.original_voice_only --book cinema
    python -m scripts.original_voice_only --book book_e317cdf3_redraw
    python -m scripts.original_voice_only --book all --dry-run
"""

import argparse
import json
import shutil
import subprocess
import sys
import wave
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend import config                                  # noqa: E402
from backend.agents.generation import compose, voice        # noqa: E402
from backend.services.media import ffmpeg_exe               # noqa: E402

# 纯插画页（原书无文字）的画面展示时长：留够让孩子看清画面，但不朗读任何内容；
# 同时 >1.2s 保证 compose 的 xfade 转场不退化成黑场。
SILENT_PAGE_SECONDS = 2.0
# 极短原文（如封面 "Kung Fu Charlie"）也补到这个下限，避免画面一闪而过
MIN_PAGE_SECONDS = 1.4
BOOKS = {
    "cinema": {"clip_source": "clips", "pages": list(range(1, 28))},
    "book_e317cdf3_redraw": {"clip_source": "merged", "pages": list(range(2, 13))},
}


def wav_seconds(p: Path) -> float:
    try:
        with wave.open(str(p), "rb") as w:
            return w.getnframes() / float(w.getframerate() or 16000)
    except Exception:
        return 0.0


def silence_wav(dst: Path, seconds: float = SILENT_PAGE_SECONDS) -> Path:
    """纯插画页的极短静音占位：无语音、无对白、无剧情。"""
    dst.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(dst), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x00" * int(16000 * seconds) * 2)
    return dst


def pad_wav(path: Path, target: float) -> None:
    """极短原文音轨补静音到下限，保证 xfade 与该页画面展示时间。"""
    cur = wav_seconds(path)
    if cur >= target or cur <= 0:
        return
    with wave.open(str(path), "rb") as w:
        params = w.getparams()
        raw = w.readframes(w.getnframes())
    with wave.open(str(path), "wb") as w:
        w.setparams(params)
        w.writeframes(raw)
        w.writeframes(b"\x00" * int(params.framerate * (target - cur)) * params.sampwidth)


def original_text(book_id: str) -> dict:
    f = ROOT / "data" / "original_text" / f"{book_id}.json"
    if not f.is_file():
        raise SystemExit(f"缺原文朗读稿：{f}")
    return json.loads(f.read_text(encoding="utf-8"))["pages"]


def prepare_clips(out: Path, book_id: str, pages: list) -> dict:
    """取干净画面片段。

    cinema 直接用 clips/（擦过水印、修过比例的原画直通动画）；
    中文重绘本的 clips/ 有分镜拆分（p007a/b），成片实际用的是 merged/ 的
    整页片段，所以从 merged/ 抽视频流另存，避免 compose 覆盖时自读自写。
    """
    spec = BOOKS[book_id]
    src_dir = out / spec["clip_source"]
    dst_dir = out / "clips_original_only"
    dst_dir.mkdir(exist_ok=True)
    got = {}
    for no in pages:
        src = src_dir / f"p{no:03d}.mp4"
        dst = dst_dir / f"p{no:03d}.mp4"
        if not src.exists():
            print(f"  [!] p{no:03d} 缺画面片段 {src.name}，跳过")
            continue
        if spec["clip_source"] == "merged":
            # 去掉 merged 里自带的旧自造音轨，只留画面
            subprocess.run([ffmpeg_exe(), "-y", "-loglevel", "error",
                            "-i", str(src), "-an", "-c:v", "copy", str(dst)],
                           check=True, capture_output=True)
        else:
            if dst.resolve() != src.resolve():
                shutil.copy2(src, dst)
        got[no] = dst
    return got


def rerecord(out: Path, pages_text: dict, pages: list, dry: bool) -> dict:
    audio_dir = out / "audio"
    audio_dir.mkdir(exist_ok=True)
    backup = out / "audio_before_original_only"
    if not dry and not backup.exists():
        shutil.copytree(audio_dir, backup)
        print(f"  旧音轨已备份 → {backup.name}/")

    result = {}
    for no in pages:
        key = str(no)
        text = (pages_text.get(key) or "").strip()
        label = "原文" if text else "纯图(静音)"
        if dry:
            print(f"  p{no:03d} [{label}] {text[:70]}")
            result[no] = 0.0
            continue
        if text:
            wav = voice.render({"page_no": no, "narration": text, "lines": []}, out)
            wav = Path(wav)
            target = audio_dir / f"p{no:03d}.wav"
            if wav.resolve() != target.resolve():
                shutil.copy2(wav, target)
            # voice.render 会写 seg_*.wav 中间片段；整页音轨已合并到 pNNN.wav
            dur = wav_seconds(target)
        else:
            target = audio_dir / f"p{no:03d}.wav"
            silence_wav(target)
            dur = wav_seconds(target)
        pad_wav(target, MIN_PAGE_SECONDS)
        dur = wav_seconds(target)
        result[no] = dur
        print(f"  p{no:03d} [{label}] {dur:5.2f}s  {text[:64]}")
    return result


def clean_segments(out: Path, book_id: str, pages_text: dict, dry: bool) -> None:
    """清掉段级索引里旧链路留下的自造人物对白转写。

    caption / vlm_scene 是画面理解结果（用于检索），保留；但 asr_transcript
    原本存的是「系统自编的角色台词」，成片配音已改为只念原文，这里同步改成
    该页原文，避免问答链路把自造对白当证据再念给孩子听。
    """
    f = out / "structured" / "segments.json"
    if not f.is_file():
        return
    data = json.loads(f.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        return
    n = 0
    for seg in data:
        no = int(seg.get("page_no") or 0)
        seg["asr_transcript"] = (pages_text.get(str(no)) or "").strip()
        n += 1
    if not dry:
        shutil.copy2(f, f.with_suffix(".json.bak_original_only"))
        f.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                     encoding="utf-8")
    print(f"  段级索引 {n} 段：asr_transcript 已改为该页原文")


def recompose(out: Path, book_id: str, clips: dict, durs: dict, dry: bool) -> None:
    shots = []
    for no in sorted(clips):
        dur = durs.get(no, 0.0)
        if dur <= 0:
            dur = SILENT_PAGE_SECONDS
        shots.append((SimpleNamespace(page_no=no), {"duration_s": dur},
                      clips[no], out / "audio" / f"p{no:03d}.wav"))
    if dry:
        total = sum(max(durs.get(n, 0), SILENT_PAGE_SECONDS) for n in clips)
        print(f"  [dry-run] {len(shots)} 页，音轨合计 {total:.1f}s（xfade 后略短）")
        return
    final = compose.merge(shots, out, fade=True, transition="xfade")
    if not final or not Path(final).exists():
        raise SystemExit("成片合成失败")
    print(f"  成片：{Path(final).name} "
          f"{Path(final).stat().st_size/1048576:.2f} MB / {len(shots)} 页")
    try:
        from scripts.reindex_timestamps import fix_book
        print("  ", fix_book(book_id))
    except Exception as e:
        print(f"  时间戳重算跳过：{e}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--book", default="all", choices=[*BOOKS, "all"])
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    ids = list(BOOKS) if args.book == "all" else [args.book]

    for book_id in ids:
        spec = BOOKS[book_id]
        out = config.OUTPUT_DIR / book_id
        pages_text = original_text(book_id)
        print(f"\n=== {book_id}（{len(spec['pages'])} 页，只念书中原文）===")
        durs = rerecord(out, pages_text, spec["pages"], args.dry_run)
        clean_segments(out, book_id, pages_text, args.dry_run)
        clips = prepare_clips(out, book_id, spec["pages"])
        recompose(out, book_id, clips, durs, args.dry_run)
        spoken = sum(v for v in durs.values())
        print(f"  音轨合计 {spoken:.1f}s；有原文 "
              f"{sum(1 for k,v in pages_text.items() if str(v).strip())} 页，"
              f"纯插画静音 {sum(1 for k,v in pages_text.items() if not str(v).strip())} 页")


if __name__ == "__main__":
    main()
