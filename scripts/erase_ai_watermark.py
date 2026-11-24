#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""擦掉绘本画面里「AI 生成的字」（右下角「AI生成」水印 / 中文乱码字幕）。

背景：图生视频模型会在画面右下角烧一层浅灰「AI生成」水印；旧版还曾把
中文 narrative_event 当字幕画进画面。这些都不是原书印刷内容，重生成也可能
再冒出来，所以本地逐帧擦掉最稳——不调上游、不耗额度。

做法：每帧从**同帧顶部大片纯纸面**取一块同尺寸纹理，四边羽化后覆盖右下角
水印带。只动这一小块；插画、原书英文印刷正文、页码、动画全部原样保留。
用同帧而非首帧作源，推拉镜头下纸面纹理跟着动，不会出现冻结色块。

用法：
    python -m scripts.erase_ai_watermark --book cinema
    python -m scripts.erase_ai_watermark --book cinema --static-only
    python -m scripts.erase_ai_watermark --book cinema --clips-only
擦完片段后重合成成片：
    python -m scripts.clean_english_video --book cinema --recompose-only
"""

import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.services.media import ffmpeg_exe  # noqa: E402

# 水印带相对坐标 x0,y0,x1,y1；源纹理取画面顶部同尺寸纸面
X0, Y0, X1, Y1 = 0.775, 0.915, 1.0, 0.992
SRC_Y = 0.06


def cover(frame: np.ndarray) -> np.ndarray:
    """用同帧顶部纯纸面羽化覆盖右下角水印带。"""
    h, w = frame.shape[:2]
    x0, x1 = int(w * X0), int(w * X1)
    y0, y1 = int(h * Y0), int(h * Y1)
    bh = y1 - y0
    sy = int(h * SRC_Y)
    if bh < 8 or x1 - x0 < 8 or sy + bh > h:
        return frame
    src = frame[sy:sy + bh, x0:x1].copy()
    alpha = np.ones((bh, x1 - x0), np.float32)
    feather = max(4, min(16, bh // 5))
    for i in range(feather):
        v = float(i) / feather
        alpha[i, :] = np.minimum(alpha[i, :], v)
        alpha[-1 - i, :] = np.minimum(alpha[-1 - i, :], v)
        alpha[:, i] = np.minimum(alpha[:, i], v)
        alpha[:, -1 - i] = np.minimum(alpha[:, -1 - i], v)
    alpha = alpha[:, :, None]
    dst = frame[y0:y1, x0:x1].astype(np.float32)
    frame[y0:y1, x0:x1] = np.clip(
        dst * (1 - alpha) + src.astype(np.float32) * alpha, 0, 255
    ).astype(np.uint8)
    return frame


def _backup(path: Path, backup_dir: Path) -> None:
    dst = backup_dir / path.parent.name / path.name
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not dst.exists():
        shutil.copy2(path, dst)


def erase_image(path: Path, backup_dir: Path) -> bool:
    im = cv2.imread(str(path))
    if im is None:
        return False
    out = cover(im.copy())
    _backup(path, backup_dir)
    return bool(cv2.imwrite(str(path), out))


def erase_clip(path: Path, backup_dir: Path) -> bool:
    cap = cv2.VideoCapture(str(path))
    fps = cap.get(cv2.CAP_PROP_FPS) or 24.0
    frames = []
    while True:
        ok, fr = cap.read()
        if not ok:
            break
        frames.append(cover(fr))
    cap.release()
    if len(frames) < 2:
        return False
    tmp = Path(tempfile.mkdtemp(prefix="pp_wm_"))
    try:
        for i, fr in enumerate(frames):
            cv2.imwrite(str(tmp / f"f_{i:05d}.png"), fr)
        out = path.with_suffix(".clean.mp4")
        cmd = [ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", "error",
               "-framerate", f"{fps:.4f}", "-i", str(tmp / "f_%05d.png"),
               "-c:v", "libx264", "-preset", "fast", "-crf", "18",
               "-pix_fmt", "yuv420p", str(out)]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        if r.returncode != 0 or not out.exists() or out.stat().st_size < 1000:
            print(f"    编码失败: {r.stderr[-200:]}", flush=True)
            return False
        _backup(path, backup_dir)
        out.replace(path)
        return True
    finally:
        for f in tmp.glob("*.png"):
            try:
                f.unlink()
            except OSError:
                pass
        try:
            tmp.rmdir()
        except OSError:
            pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--book", default="cinema")
    ap.add_argument("--static-only", action="store_true")
    ap.add_argument("--clips-only", action="store_true")
    args = ap.parse_args()

    out = ROOT / "output" / args.book
    if not out.exists():
        raise SystemExit(f"找不到 {out}")
    backup_dir = out / ".bak_ai_text"
    backup_dir.mkdir(exist_ok=True)

    if not args.clips_only:
        n = 0
        for sub in ("keyframes", "pages_edit", "pages_clean"):
            d = out / sub
            if not d.exists():
                continue
            for p in sorted(d.glob("*.png")):
                if erase_image(p, backup_dir):
                    n += 1
        print(f"[{args.book}] 静态页图已擦 {n} 张（原文件备份在 {backup_dir.name}/）", flush=True)

    if not args.static_only:
        d = out / "clips"
        n = 0
        for p in sorted(d.glob("p*.mp4")):
            if p.name.endswith(".clean.mp4") or ".with_text" in p.name:
                continue
            ok = erase_clip(p, backup_dir)
            print(f"  {p.name}: {'已擦除' if ok else '失败'}", flush=True)
            if ok:
                n += 1
        print(f"[{args.book}] 动画片段已擦 {n} 段", flush=True)


if __name__ == "__main__":
    main()
