"""ffmpeg 可执行文件定位：优先系统 PATH，其次用 imageio-ffmpeg 附带的静态二进制。
合成/动效模块统一从这里取，避免要求用户单独安装 ffmpeg。"""

import shutil
from functools import lru_cache
from typing import Optional


@lru_cache(maxsize=1)
def ffmpeg_exe() -> str:
    """返回可用的 ffmpeg 路径；找不到返回字符串 "ffmpeg"（交由调用方报错降级）。"""
    sys_ffmpeg = shutil.which("ffmpeg")
    if sys_ffmpeg:
        return sys_ffmpeg
    try:
        import imageio_ffmpeg
        bundled = imageio_ffmpeg.get_ffmpeg_exe()
        if bundled:
            return bundled
    except Exception:
        pass
    return "ffmpeg"


@lru_cache(maxsize=1)
def ffmpeg_available() -> bool:
    import subprocess
    try:
        return subprocess.run([ffmpeg_exe(), "-version"],
                               capture_output=True, timeout=10).returncode == 0
    except Exception:
        return False


def video_size(path) -> Optional[tuple]:
    """读视频画幅 (w, h)；读不到返回 None。纯 ffmpeg，不引入额外依赖。"""
    import re
    import subprocess
    try:
        r = subprocess.run([ffmpeg_exe(), "-hide_banner", "-i", str(path)],
                           capture_output=True, text=True, errors="ignore", timeout=20)
        m = re.search(r"Video:.*?,\s*(\d{2,5})x(\d{2,5})\b", r.stderr or "")
        if m:
            return int(m.group(1)), int(m.group(2))
    except Exception:
        pass
    return None


def image_size(path) -> Optional[tuple]:
    """读图片 (宽, 高)；PIL 不可用时返回 None。"""
    try:
        from PIL import Image
        with Image.open(path) as im:
            return im.size
    except Exception:
        return None


def restore_clip_aspect(clip, ref_wh, target_wh=None, crf=18) -> bool:
    """把被非等比拉伸的片段还原到「原书页图」的比例。

    图生视频上游会把竖版原页（如 863x1276）硬拉成 1280x720 输出，人物被
    横向拉宽、上下被裁切。这里按参考图比例做一次非等比 scale 把画面压回去，
    帧数 / 帧率 / 时长都不变，配音与页间转场不受影响。

    画面比例永远由原书页图决定；检索 / 热点 / 高亮层只是透明叠加，
    不得为了对齐热点去改动画面像素比例。

    ref_wh:    原书页图 (宽, 高)
    target_wh: 目标画幅，默认按参考图偶数化；传它可以和书内其余页统一
    """
    from pathlib import Path
    import subprocess

    src = Path(clip)
    size = video_size(src)
    if not size:
        return False
    w, h = size
    rw, rh = ref_wh
    if not rw or not rh:
        return False
    cur, ref = w / h, rw / rh
    if abs(cur - ref) / ref < 0.05:
        return False                      # 比例本来就正常，幂等跳过

    if target_wh:
        tw, th = int(target_wh[0]), int(target_wh[1])
    else:
        tw, th = rw + (rw % 2), rh + (rh % 2)
    out = src.with_suffix(".aspect.mp4")
    cmd = [ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", "error",
           "-i", str(src), "-vf",
           f"scale={tw}:{th}:flags=lanczos,setsar=1",
           "-c:v", "libx264", "-preset", "fast", "-crf", str(crf),
           "-pix_fmt", "yuv420p", "-an", str(out)]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=600)
        if r.returncode != 0 or not out.exists() or out.stat().st_size < 1000:
            out.unlink(missing_ok=True)
            return False
        out.replace(src)
        return True
    except Exception:
        out.unlink(missing_ok=True)
        return False
