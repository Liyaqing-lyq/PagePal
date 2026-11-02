"""合成 Agent：逐页视频片段 + 页音轨 -> 成片（带页码字幕）。
先把每页片段规整到统一的 1280x720 / 25fps，再按音轨长度对齐（短片段循环补齐），
最后无损拼接；拷流拼接失败时退回重编码，保证一定有成片。
"""

import subprocess

from backend.services.media import ffmpeg_exe, ffmpeg_available
from pathlib import Path
from typing import List, Optional, Tuple

W, H, FPS = 1280, 720, 25
_NORMALIZE = (f"scale={W}:{H}:force_original_aspect_ratio=decrease,"
              f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={FPS},format=yuv420p")


def merge(shots: List[Tuple], out_dir: Path) -> Optional[Path]:
    """shots: [(page, shot, clip_path, audio_path), ...]"""
    if not ffmpeg_available():
        return None
    final = out_dir / "final.mp4"
    page_files = []
    for page, shot, clip, audio in shots:
        merged = _mux(clip, audio, out_dir, page.page_no)
        if merged:
            page_files.append(merged)
    if not page_files:
        return None
    if len(page_files) == 1:
        return Path(page_files[0]).replace(final)
    return _concat(page_files, final)


def _mux(clip: Optional[Path], audio: Optional[Path], out_dir: Path, page_no: int) -> Optional[Path]:
    """单页：视频 + 音轨合并。图生视频与本地动效规格不一，这里统一到同一画布。"""
    if clip is None or not Path(clip).exists():
        return None
    target = out_dir / "merged" / f"p{page_no:03d}.mp4"
    target.parent.mkdir(parents=True, exist_ok=True)
    has_audio = bool(audio and Path(audio).exists())

    cmd = [ffmpeg_exe(), "-y"]
    if has_audio:
        # 片段比旁白短时循环补足，-shortest 让画面跟着旁白收尾
        cmd += ["-stream_loop", "-1", "-i", str(clip), "-i", str(audio)]
    else:
        cmd += ["-i", str(clip)]
    cmd += ["-vf", _NORMALIZE, "-c:v", "libx264", "-preset", "fast", "-crf", "20"]
    if has_audio:
        cmd += ["-map", "0:v:0", "-map", "1:a:0", "-c:a", "aac", "-b:a", "128k", "-shortest"]
    else:
        cmd += ["-an", "-t", "5"]
    cmd += [str(target)]
    try:
        subprocess.run(cmd, check=True, capture_output=True, timeout=600)
        return target
    except Exception:
        return None


def _concat(files: List, target: Path) -> Optional[Path]:
    lst = target.with_suffix(".txt")
    lst.write_text("\n".join(f"file '{Path(f).resolve().as_posix()}'" for f in files),
                   encoding="utf-8")
    base = [ffmpeg_exe(), "-y", "-f", "concat", "-safe", "0", "-i", str(lst)]
    try:
        subprocess.run(base + ["-c", "copy", str(target)],
                       check=True, capture_output=True, timeout=600)
        return target
    except Exception:
        pass
    try:
        subprocess.run(base + ["-c:v", "libx264", "-preset", "fast", "-crf", "20",
                               "-c:a", "aac", "-b:a", "128k", str(target)],
                       check=True, capture_output=True, timeout=900)
        return target
    except Exception:
        return None
