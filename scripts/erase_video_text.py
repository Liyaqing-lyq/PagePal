#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""擦掉图生视频模型「凭空写在画面上」的文字。

有的页（尤其是没有印刷正文的空白页）i2v 会在画面底部补出几句中文，
提示词写 "no captions" 也没用——模型把它当成绘本该有的排版补上了。
这些字不是原页内容，重生成也可能再冒出来，所以直接逐帧擦掉最稳。

做法：取该片段**首帧**的同一区域（首帧通常是干净的纸面，纹理完全一致），
覆盖后续帧的对应区域，边缘做羽化过渡，避免推拉镜头带来的接缝。
只动指定矩形，画面其余部分的动画完整保留。

用法：
    python -m scripts.erase_video_text --book cinema --pages 1 \
        --region 0.12,0.80,0.88,0.95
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

from backend.services.media import ffmpeg_exe   # noqa: E402


def erase_one(clip: Path, region) -> bool:
    x0, y0, x1, y1 = region
    cap = cv2.VideoCapture(str(clip))
    fps = cap.get(cv2.CAP_PROP_FPS) or 24.0
    frames = []
    while True:
        ok, fr = cap.read()
        if not ok:
            break
        frames.append(fr)
    cap.release()
    if len(frames) < 2:
        return False
    h, w = frames[0].shape[:2]
    X0, X1 = int(w * x0), int(w * x1)
    Y0, Y1 = int(h * y0), int(h * y1)
    if X1 - X0 < 8 or Y1 - Y0 < 8:
        return False

    ref = frames[0][Y0:Y1, X0:X1].copy()
    rh, rw = ref.shape[:2]
    # 羽化：中心完全用干净首帧，四边线性过渡回当前帧
    alpha = np.ones((rh, rw), np.float32)
    feather = max(4, min(18, min(rh, rw) // 6))
    for i in range(feather):
        v = float(i) / feather
        alpha[i, :] = np.minimum(alpha[i, :], v)
        alpha[-1 - i, :] = np.minimum(alpha[-1 - i, :], v)
        alpha[:, i] = np.minimum(alpha[:, i], v)
        alpha[:, -1 - i] = np.minimum(alpha[:, -1 - i], v)
    alpha = alpha[:, :, None]

    tmp = Path(tempfile.mkdtemp(prefix="pp_erase_"))
    try:
        for i, fr in enumerate(frames):
            roi = fr[Y0:Y1, X0:X1].astype(np.float32)
            fr[Y0:Y1, X0:X1] = np.clip(
                roi * (1 - alpha) + ref.astype(np.float32) * alpha, 0, 255
            ).astype(np.uint8)
            cv2.imwrite(str(tmp / f"f_{i:05d}.png"), fr)
        out = clip.with_suffix(".clean.mp4")
        cmd = [ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", "error",
               "-framerate", f"{fps:.4f}", "-i", str(tmp / "f_%05d.png"),
               "-c:v", "libx264", "-preset", "fast", "-crf", "18",
               "-pix_fmt", "yuv420p", str(out)]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        if r.returncode != 0 or not out.exists() or out.stat().st_size < 1000:
            print(f"   编码失败: {r.stderr[-200:]}")
            return False
        backup = clip.with_suffix(".with_text.mp4")
        if not backup.exists():
            shutil.copy2(clip, backup)
        out.replace(clip)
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
    ap.add_argument("--pages", required=True, help="逗号分隔页号，如 1,4,10")
    ap.add_argument("--region", default="0.12,0.80,0.88,0.95",
                    help="相对坐标 x0,y0,x1,y1（默认覆盖页底正文带）")
    args = ap.parse_args()

    region = tuple(float(x) for x in args.region.split(","))
    assert len(region) == 4
    out = ROOT / "output" / args.book
    for p in args.pages.replace("，", ",").split(","):
        if not p.strip().isdigit():
            continue
        clip = out / "clips" / f"p{int(p):03d}.mp4"
        if not clip.exists():
            print(f"  跳过 {clip.name}（不存在）")
            continue
        ok = erase_one(clip, region)
        print(f"  {clip.name}: {'已擦除文字' if ok else '处理失败'}")


if __name__ == "__main__":
    main()
