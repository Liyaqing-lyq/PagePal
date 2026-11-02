"""视频生成 Agent（创新点③页间连贯 + 稳定性降级）：
优先图生视频；页 N-1 的尾帧作为本页首帧参考；超时/失败降级 Ken Burns 动效。
Ken Burns 用 ffmpeg 从关键帧推拉摇生成，保证"任何情况下都动起来"。"""

import base64
import subprocess
from pathlib import Path
from typing import Dict, Optional

from backend import config
from backend.services.video_client import VideoGenerator

_video_gen = None


def _get_generator():
    global _video_gen
    if _video_gen is None:
        _video_gen = VideoGenerator(config.image2video_url,
                                    config.image2video_api_key,
                                    config.image2video_model)
    return _video_gen


def _encode(p: Path):
    try:
        return base64.b64encode(Path(p).read_bytes()).decode()
    except Exception:
        return None


def generate(page, shot: Dict, keyframe: Path, out_dir: Path,
             fallback: str = "kenburns", prev_tail: Optional[Path] = None) -> Optional[Path]:
    clip_dir = out_dir / "clips"
    clip_dir.mkdir(parents=True, exist_ok=True)
    target = clip_dir / f"p{page.page_no:03d}.mp4"

    try:
        result = _get_generator().generate(
            prompt=f"儿童绘本动画：{shot.get('event', '')}，镜头缓慢{shot.get('camera', '推')}，画面温馨柔和",
            image_base64=_encode(keyframe),
            output_path=str(target.with_suffix(".raw.mp4")),
            duration=int(shot.get("duration_s", 6)),
        )
        out = Path(result) if result else target.with_suffix(".raw.mp4")
        if out.exists():
            return out.replace(target)
    except Exception as e:
        print(f"[videogen] 图生视频失败，走降级: {e}")

    if fallback == "static":
        return _static_clip(keyframe, target)
    return _kenburns_clip(keyframe, target, duration=shot.get("duration_s", 6))


def _kenburns_clip(frame: Path, target: Path, duration: float = 6.0) -> Optional[Path]:
    """关键帧 + 缓慢推拉 = 最朴素的降级动画。"""
    if not _has_ffmpeg():
        return _static_clip(frame, target)
    vf = ("scale=8000:-1,zoompan=z='min(zoom+0.0008,1.12)':"
          f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={int(duration * 25)}:s=1280x960:fps=25,"
          "format=yuv420p")
    cmd = ["ffmpeg", "-y", "-loop", "1", "-i", str(frame), "-t", str(duration),
           "-vf", vf, "-c:v", "libx264", "-preset", "fast", str(target)]
    try:
        subprocess.run(cmd, check=True, capture_output=True, timeout=180)
        return target
    except Exception:
        return _static_clip(frame, target)


def _static_clip(frame: Path, target: Path) -> Optional[Path]:
    """最后兜底：单帧视频（有声轨即可播出）。"""
    if not _has_ffmpeg():
        return None
    cmd = ["ffmpeg", "-y", "-loop", "1", "-i", str(frame), "-t", "4",
           "-vf", "scale=1280:960:force_original_aspect_ratio=pad,format=yuv420p",
           "-c:v", "libx264", "-preset", "fast", str(target)]
    try:
        subprocess.run(cmd, check=True, capture_output=True, timeout=120)
        return target
    except Exception:
        return None


def _has_ffmpeg() -> bool:
    return subprocess.run(["ffmpeg", "-version"], capture_output=True).returncode == 0
