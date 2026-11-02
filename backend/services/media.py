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
