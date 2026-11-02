"""视频生成 Agent（创新点③页间连贯 + 稳定性降级）：
真图生视频优先，整本绘本一次提交、并行等待出队（排队是瓶颈，串行会线性叠加）；
任何一页失败/超时只降级该页（Ken Burns 推拉），不影响整本产出。
"""

import base64
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from backend import config
from backend.services.media import ffmpeg_exe, ffmpeg_available
from backend.services.video_client import create_video_generator

_video_gen = None


def _get_generator():
    global _video_gen
    if _video_gen is None:
        _video_gen = create_video_generator(config.image2video_url,
                                            config.image2video_api_key,
                                            config.image2video_model)
    return _video_gen


def _encode(p: Path):
    try:
        return base64.b64encode(Path(p).read_bytes()).decode()
    except Exception:
        return None


def _prompt(shot: Dict) -> str:
    return (f"儿童绘本动画：{shot.get('event', '')}，镜头缓慢{shot.get('camera', '推')}，"
            f"角色表情自然、动作轻微，画面温馨柔和，儿童绘本插画质感")


def _clip_target(out_dir: Path, page_no: int) -> Path:
    d = out_dir / "clips"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"p{page_no:03d}.mp4"


def generate(page, shot: Dict, keyframe: Path, out_dir: Path,
             fallback: str = "kenburns", prev_tail: Optional[Path] = None) -> Optional[Path]:
    """单页生成（保留的简单入口，内部复用批处理）。"""
    return generate_batch([(page, shot, keyframe)], out_dir, fallback=fallback).get(page.page_no)


def generate_batch(items: List[Tuple], out_dir: Path,
                   fallback: str = "kenburns",
                   log=print) -> Dict[int, Path]:
    """items: [(page, shot, keyframe), ...] -> {page_no: clip_path}

    先并发提交全部任务，再并发轮询；出队即下载。未成功的页按 fallback 兜底。
    """
    results: Dict[int, Path] = {}
    gen = _get_generator()
    tasks: List[Tuple] = []

    if gen is not None and hasattr(gen, "submit") and hasattr(gen, "poll"):
        for page, shot, keyframe in items:
            b64 = _encode(keyframe)
            if not b64:
                continue
            try:
                rid = gen.submit(_prompt(shot),
                                 image_ref=f"data:image/png;base64,{b64}")
            except Exception as e:
                log(f"[videogen] 第{page.page_no}页提交失败: {e}")
                rid = None
            if rid:
                tasks.append((page, rid))

    if tasks:
        log(f"[videogen] 已提交 {len(tasks)} 条图生视频任务，并行等待出队（最长 "
            f"{getattr(gen, 'max_wait_s', 0) // 60} 分钟）")

        def _worker(item):
            page, rid = item
            try:
                url = gen.poll(rid)
                if url:
                    target = _clip_target(out_dir, page.page_no)
                    tmp = target.with_suffix(".dl.mp4")
                    if gen._download(url, str(tmp)):
                        tmp.replace(target)
                        log(f"[videogen] 第{page.page_no}页出队完成（真实图生视频）")
                        return page.page_no, target
            except Exception as e:
                log(f"[videogen] 第{page.page_no}页生成异常: {e}")
            return page.page_no, None

        workers = max(1, min(len(tasks), config.video_parallel))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for page_no, path in pool.map(_worker, tasks):
                if path:
                    results[page_no] = path

    # 兜底：没拿到真视频的页走本地动效，保证整本不断档
    for page, shot, keyframe in items:
        if page.page_no in results:
            continue
        target = _clip_target(out_dir, page.page_no)
        if fallback == "static":
            clip = _static_clip(keyframe, target)
        else:
            clip = _kenburns_clip(keyframe, target, duration=shot.get("duration_s", 6))
        if clip:
            results[page.page_no] = clip
            log(f"[videogen] 第{page.page_no}页降级为 {fallback}（真图生视频未就绪）")
    return results


def _kenburns_clip(frame: Path, target: Path, duration: float = 6.0) -> Optional[Path]:
    """关键帧 + 缓慢推拉 = 最朴素的降级动画。"""
    if not ffmpeg_available():
        return _static_clip(frame, target)
    vf = ("scale=2400:-1,zoompan=z='min(zoom+0.0008,1.12)':"
          f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={int(duration * 25)}:s=1280x720:fps=25,"
          "format=yuv420p")
    cmd = [ffmpeg_exe(), "-y", "-loop", "1", "-i", str(frame), "-t", str(duration),
           "-vf", vf, "-c:v", "libx264", "-preset", "fast", str(target)]
    try:
        subprocess.run(cmd, check=True, capture_output=True, timeout=180)
        return target
    except Exception:
        return _static_clip(frame, target)


def _static_clip(frame: Path, target: Path) -> Optional[Path]:
    """最后兜底：单帧视频（有声轨即可播出）。"""
    if not ffmpeg_available():
        return None
    cmd = [ffmpeg_exe(), "-y", "-loop", "1", "-i", str(frame), "-t", "4",
           "-vf", "scale=1280:720:force_original_aspect_ratio=decrease,"
                  "pad=1280:720:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p",
           "-c:v", "libx264", "-preset", "fast", str(target)]
    try:
        subprocess.run(cmd, check=True, capture_output=True, timeout=120)
        return target
    except Exception:
        return None
