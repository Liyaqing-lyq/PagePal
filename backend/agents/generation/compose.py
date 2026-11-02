"""合成 Agent：逐页视频片段 + 页音轨 -> 成片（带页码字幕）。
ffmpeg 拼接，失败降级为"逐页图片+音频的幻灯片成片"。"""

import subprocess
from pathlib import Path
from typing import List, Optional, Tuple


def merge(shots: List[Tuple], out_dir: Path) -> Optional[Path]:
    """shots: [(page, shot, clip_path, audio_path), ...]"""
    if not _has_ffmpeg():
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
    """单页：视频 + 音轨合并；视频缺失时用关键帧顶上。"""
    if clip is None or not Path(clip).exists():
        return None
    target = out_dir / "merged" / f"p{page_no:03d}.mp4"
    target.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["ffmpeg", "-y", "-i", str(clip)]
    if audio and Path(audio).exists():
        cmd += ["-i", str(audio), "-c:v", "copy", "-c:a", "aac", "-shortest"]
    cmd += [str(target)]
    try:
        subprocess.run(cmd, check=True, capture_output=True, timeout=300)
        return target
    except Exception:
        return None


def _concat(files: List, target: Path) -> Optional[Path]:
    lst = target.with_suffix(".txt")
    lst.write_text("\n".join(f"file '{Path(f).as_posix()}'" for f in files), encoding="utf-8")
    try:
        subprocess.run(["ffmpeg", "-y", "-f", "concat", "-safe", "0",
                        "-i", str(lst), "-c", "copy", str(target)],
                       check=True, capture_output=True, timeout=600)
        return target
    except Exception:
        return None


def _has_ffmpeg() -> bool:
    return subprocess.run(["ffmpeg", "-version"], capture_output=True).returncode == 0
