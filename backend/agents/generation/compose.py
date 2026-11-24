"""合成 Agent：逐页视频片段 + 页音轨 -> 成片（带页码字幕）。
先把每页片段规整到统一的 1280x720 / 25fps，再按音轨长度对齐（短片段循环补齐），
最后无损拼接；拷流拼接失败时退回重编码，保证一定有成片。
"""

import subprocess

from backend.services.media import ffmpeg_exe, ffmpeg_available
from pathlib import Path
from typing import List, Optional, Tuple

W, H, FPS = 1280, 720, 25


def _shot_key(page) -> str:
    """用 clip_key 命名中间文件，拆出来的两个镜头才不会互相覆盖。"""
    return str(getattr(page, 'clip_key', '') or f"p{int(page.page_no):03d}")


def _canvas_chain(fade_in: float = 0.0, fade_out: float = 0.0) -> str:
    """把任意画幅的片段放进 1280x720 画布。

    背景 = 自身放大裁切 + 高斯虚化，前景 = 等比完整保留居中。
    早先用 pad 补黑边，方形/竖版片段两侧是纯黑，投屏时像"坏的"；
    换成虚化底以后，画幅不一致也不露黑边，页面内容还完整。
    """
    chain = (
        f"split=2[bg][fg];"
        f"[bg]scale={W}:{H}:force_original_aspect_ratio=increase,"
        f"crop={W}:{H},gblur=sigma=40[bgb];"
        f"[fg]scale={W}:{H}:force_original_aspect_ratio=decrease[fgs];"
        f"[bgb][fgs]overlay=(W-w)/2:(H-h)/2,setsar=1,fps={FPS}"
    )
    if fade_in:
        chain += f",fade=t=in:st=0:d={fade_in}"
    if fade_out:
        chain += f",fade=t=out:st={fade_out:.2f}:d=0.5"
    return chain + ",format=yuv420p[v]"


def merge(shots: List[Tuple], out_dir: Path, fade: bool = True,
          transition: str = "xfade") -> Optional[Path]:
    """shots: [(page, shot, clip_path, audio_path), ...]

    transition="xfade"（默认）：页与页之间做真正的交叉淡化，
    上一页画面淡出的同时下一页画面淡入，视觉上首尾相接、无黑场，
    这是创新点③"页间连贯"在视频层的落地。
    交叉淡化失败（片段规格异常/ffmpeg 不支持）时自动退回
    "逐页淡入淡出 + 拼接"的黑场转场方案，保证一定有成片。
    """
    if not ffmpeg_available():
        return None
    final = out_dir / "final.mp4"

    page_files, durs = [], []
    for page, shot, clip, audio in shots:
        merged = _mux(clip, audio, out_dir, _shot_key(page), fade=False)
        if merged:
            page_files.append(merged)
            durs.append(_wav_duration(audio))

    if not page_files:
        return None
    if len(page_files) == 1:
        return Path(page_files[0]).replace(final)

    if transition == "xfade" and all(d > 1.2 for d in durs):
        if _concat_xfade(page_files, durs, final):
            return final
        # 段数多时一次写完整条 filter 会栈溢出，改两两串联再试一遍
        if _concat_xfade_chain(page_files, durs, final):
            return final

    # 退回方案：逐页烧黑场淡入淡出后顺序拼接
    page_files = []
    for page, shot, clip, audio in shots:
        merged = _mux(clip, audio, out_dir, _shot_key(page), fade=fade)
        if merged:
            page_files.append(merged)
    return _concat(page_files, final)


def _mux(clip: Optional[Path], audio: Optional[Path], out_dir: Path, key: str,
         fade: bool = True) -> Optional[Path]:
    """单页：视频 + 音轨合并。图生视频与本地动效规格不一，这里统一到同一画布。"""
    if clip is None or not Path(clip).exists():
        return None
    target = out_dir / 'merged' / f'{key}.mp4'
    target.parent.mkdir(parents=True, exist_ok=True)
    has_audio = bool(audio and Path(audio).exists())
    dur = _wav_duration(audio) if has_audio else 0.0

    # 翻页转场：首尾黑场淡入淡出，时长按本页音轨算
    fade_in, fade_out = 0.0, 0.0
    af = "anull"
    if fade and dur > 1.6:
        fade_in, fade_out = 0.5, max(dur - 0.7, 0.6)
        af = f"afade=t=in:st=0:d=0.3,afade=t=out:st={max(dur - 0.5, 0.4):.2f}:d=0.4"
    elif fade:
        fade_in = 0.3
    fc = _canvas_chain(fade_in, fade_out)

    cmd = [ffmpeg_exe(), "-y"]
    if has_audio:
        # 片段比旁白短时循环补足；用 -t 钉死本页时长。
        # 只靠 -shortest 不靠谱：-stream_loop -1 搭配 -shortest 会多播小半轮，
        # 每页多出约 2 秒，27 页累计能让成片比时间轴长 28 秒，跳页就全错位了。
        cmd += ["-stream_loop", "-1", "-i", str(clip), "-i", str(audio)]
    else:
        cmd += ["-i", str(clip)]
    cmd += ["-filter_complex", fc, "-map", "[v]",
            "-c:v", "libx264", "-preset", "fast", "-crf", "20"]
    if has_audio:
        cmd += ["-af", af, "-map", "1:a:0",
                "-c:a", "aac", "-b:a", "128k", "-shortest",
                "-t", f"{dur:.3f}"]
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


def _concat_xfade(files: List, durs: List[float], target: Path,
                  fade: float = 0.6, audio_fade: float = 0.3) -> bool:
    """用 xfade + acrossfade 把各页交叉淡化成一整条片。

    offset_i = 前 i 段总时长 - i * fade，即每一段提前 fade 秒开始接班，
    于是"上一页的最后一帧"与"下一页的第一帧"在时间轴上重叠过渡。

    音频用比画面更短的 audio_fade：画面叠 0.6s 好看，但声音叠太久会把
    上一页最后一个字"吞掉"，听感就是"话没说完"。
    """
    if len(files) < 2 or len(files) != len(durs):
        return False
    cmd = [ffmpeg_exe(), "-y"]
    for f in files:
        cmd += ["-i", str(f)]

    v, a = "[0:v]", "[0:a]"
    offset, parts = 0.0, []
    for i in range(1, len(files)):
        offset += durs[i - 1] - fade
        if offset <= 0:
            return False
        nv, na = f"[v{i}]", f"[a{i}]"
        parts.append(f"{v}[{i}:v]xfade=transition=fade:duration={fade}:"
                     f"offset={offset:.3f}{nv}")
        parts.append(f"{a}[{i}:a]acrossfade=d={audio_fade}:c1=tri:c2=tri{na}")
        v, a = nv, na

    cmd += ["-filter_complex", ";".join(parts),
            "-map", v, "-map", a,
            "-c:v", "libx264", "-preset", "fast", "-crf", "20",
            # 不指定的话 xfade 之后会输出 yuv444p，部分浏览器（Safari/旧版 Edge）放不了
            "-pix_fmt", "yuv420p", "-movflags", "+faststart",
            "-c:a", "aac", "-b:a", "128k", str(target)]
    try:
        subprocess.run(cmd, check=True, capture_output=True, timeout=900)
        return target.exists() and target.stat().st_size > 0
    except Exception as e:
        print(f"[compose] 单次交叉淡化失败（多为段数过多导致 filter 栈溢出）: {e}")
        return False


def _concat_xfade_chain(files: List, durs: List[float], target: Path,
                        fade: float = 0.6, audio_fade: float = 0.3) -> bool:
    """两两串联的 xfade：每次只合并「已合成结果 + 下一段」。

    27 页的书一把梭写 27 路 filter_complex，ffmpeg 会直接崩
    （exit 3221225725 / 0xC00000FD，栈溢出），只能退回黑场硬拼，页间闪黑。
    拆成 N-1 次双输入合并后，每步复杂度恒定，画面仍是真正的交叉淡化。
    """
    if len(files) < 2 or len(files) != len(durs):
        return False
    tmp_dir = target.parent / "_xfade_tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    acc = Path(files[0])
    acc_dur = durs[0]
    try:
        for i in range(1, len(files)):
            offset = acc_dur - fade
            if offset <= 0:
                return False
            out = tmp_dir / f"step{i:03d}.mp4"
            cmd = [ffmpeg_exe(), "-y", "-i", str(acc), "-i", str(files[i]),
                   "-filter_complex",
                   f"[0:v][1:v]xfade=transition=fade:duration={fade}:"
                   f"offset={offset:.3f}[v];"
                   f"[0:a][1:a]acrossfade=d={audio_fade}:c1=tri:c2=tri[a]",
                   "-map", "[v]", "-map", "[a]",
                   "-c:v", "libx264", "-preset", "fast", "-crf", "20",
                   "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
                   str(out)]
            r = subprocess.run(cmd, capture_output=True)
            if r.returncode != 0:
                print(f"[compose] 链式转场第{i}步失败: "
                      f"{r.stderr.decode('utf-8', 'ignore')[-200:]}")
                return False
            acc = out
            acc_dur = acc_dur + durs[i] - fade
        acc.replace(target)
        return target.exists() and target.stat().st_size > 0
    finally:
        for f in tmp_dir.glob("*.mp4"):
            try:
                f.unlink()
            except OSError:
                pass
        try:
            tmp_dir.rmdir()
        except OSError:
            pass
