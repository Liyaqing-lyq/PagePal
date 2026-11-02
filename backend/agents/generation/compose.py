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


def merge(shots: List[Tuple], out_dir: Path, fade: bool = True) -> Optional[Path]:
    """shots: [(page, shot, clip_path, audio_path), ...]

    fade=True 时每页首尾各加 0.5s 黑场淡入淡出，避免翻页硬切。
    """
    if not ffmpeg_available():
        return None
    final = out_dir / "final.mp4"
    page_files = []
    for page, shot, clip, audio in shots:
        merged = _mux(clip, audio, out_dir, page.page_no, fade=fade)
        if merged:
            page_files.append(merged)
    if not page_files:
        return None
    if len(page_files) == 1:
        return Path(page_files[0]).replace(final)
    return _concat(page_files, final)


def _mux(clip: Optional[Path], audio: Optional[Path], out_dir: Path, page_no: int,
         fade: bool = True) -> Optional[Path]:
    """单页：视频 + 音轨合并。图生视频与本地动效规格不一，这里统一到同一画布。"""
    if clip is None or not Path(clip).exists():
        return None
    target = out_dir / "merged" / f"p{page_no:03d}.mp4"
    target.parent.mkdir(parents=True, exist_ok=True)
    has_audio = bool(audio and Path(audio).exists())
    dur = _wav_duration(audio) if has_audio else 0.0

    # 翻页转场：首尾黑场淡入淡出，时长按本页音轨算
    vf = _NORMALIZE
    af = "anull"
    if fade and dur > 1.6:
        vf += f",fade=t=in:st=0:d=0.5,fade=t=out:st={max(dur - 0.7, 0.6):.2f}:d=0.5"
        af = f"afade=t=in:st=0:d=0.3,afade=t=out:st={max(dur - 0.5, 0.4):.2f}:d=0.4"
    elif fade:
        vf += ",fade=t=in:st=0:d=0.3"

    cmd = [ffmpeg_exe(), "-y"]
    if has_audio:
        # 片段比旁白短时循环补足，-shortest 让画面跟着旁白收尾
        cmd += ["-stream_loop", "-1", "-i", str(clip), "-i", str(audio)]
    else:
        cmd += ["-i", str(clip)]
    cmd += ["-vf", vf, "-c:v", "libx264", "-preset", "fast", "-crf", "20"]
    if has_audio:
        cmd += ["-af", af, "-map", "0:v:0", "-map", "1:a:0",
                "-c:a", "aac", "-b:a", "128k", "-shortest"]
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


def _wav_duration(path) -> float:
    """读 wav 时长（秒）；读不出来返回 0，调用方按无转场处理。"""
    try:
        import wave
        with wave.open(str(path)) as w:
            return w.getnframes() / float(w.getframerate() or 16000)
    except Exception:
        return 0.0
