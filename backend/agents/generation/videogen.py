"""视频生成 Agent（创新点③页间连贯 + 稳定性降级）：
真图生视频优先，整本绘本一次提交、并行等待出队（排队是瓶颈，串行会线性叠加）；
任何一页失败/超时只降级该页（Ken Burns 推拉），不影响整本产出。
"""

import base64
import os
import re
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from backend import config
from backend.services.media import (ffmpeg_exe, ffmpeg_available,
                                    image_size, restore_clip_aspect)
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


# 图生视频模型会把提示词里的中文当成「要写在画面上的字幕」直接画出来。
# 英文绘本《Kung Fu Charlie》27 页全被烧进白色黑边的中文句子（"小明推着吸以
# 准备在客厅里"），根因就是 old 分支把 narrative_event 拼进了 Story beat。
# 这里做最后一道硬保险：任何中文（含中文标点）都不许进入提交给上游的提示词。
_CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\u3000-\u303f\uff00-\uffef]+")
_WS = re.compile(r"[ \t]{2,}")


def _ascii_prompt(s: str) -> str:
    """剔除汉字/中文标点，并压掉留下的空洞，保证提示词是纯视觉英文描述。"""
    return _WS.sub(" ", _CJK.sub(" ", str(s or ""))).strip()


def _prompt(shot: Dict) -> str:
    """图生视频提示词。

    分两种场景，不能共用一句：
    1) 原画直通（KEYFRAME_MODE=original）：画面是插画师成稿，且带印刷正文，
       任何推镜/重画都会毁掉教学文字 → 只做极轻微呼吸，明确不许改字。
    2) 重绘（ref / redraw）：画面是 AI 重新画的，本来就没有印刷文字，可以放开
       让角色按情节动起来，这才叫"绘本视频"。
    """
    event = (shot.get("event") or "").strip()
    mode = os.environ.get("KEYFRAME_MODE", "").strip().lower()
    redraw = mode in ("redraw", "ref")
    # motion_en 是「画面规划」产出的英文动作指令：谁、做什么、身体怎么动。
    # 用户反馈过"搭积木的动作没体现，只是把顶层积木拿起来又放下""打喷嚏没体现"，
    # 根因是提示词只写了"角色自然地走动、伸手、微笑"这类泛化描述。
    motion = (shot.get("motion_en") or "").strip()
    # 这一格里到底有几个人：i2v 会"补全"它以为缺失的角色。第 8 页画面只有
    # 背对镜头的花花，模型却把她转过来、又添了一个小满，故事逻辑直接崩掉。
    n_people = int(shot.get("on_screen_count") or len(shot.get("on_screen") or []) or 0)
    only_one = " There is exactly ONE child in this shot; do not add a second child." \
        if n_people == 1 else ""
    strict = bool(shot.get("strict_frame"))
    # 数学启蒙页恢复动画后，最大的风险是 i2v 顺手把 9 块重排成 10 块、
    # 把室内换成草地。数字锁单独成段，比夹在"保持首帧"里更压得住模型。
    count_lock = ""
    if shot.get("count_lock"):
        n = shot.get("count")
        if n:
            count_lock = (f" There are exactly {int(n)} blocks in the first frame. Keep "
                          "the exact same number of blocks, the same colours in the same "
                          "order, and the same height and shape of the tower for the whole "
                          "shot: never add, remove, merge, split or move any block. ")
        else:
            count_lock = (" Keep every block and prop exactly where it is: do not add, "
                          "remove or rearrange any block. ")
        count_lock += "Stay in the same indoor room, with the same background. "
    if redraw:
        # 注意：**不能把中文剧情原文塞进 prompt**。实测 i2v 会把那句中文当成字幕
        # 直接"写"进画面（第 7 页末段冒出白底黑字"也想和花花一起玩"），
        # 而 "No text / No captions" 这类否定句对它无效，反而诱发文字。
        # 这里只给英文的视觉动作描述，不含任何成句的中文。
        #
        # 原来没有 motion 时兜底写 "…turning their heads, smiling"，后果很严重：
        # 整本 11 个单页镜头都没带 motion，于是全部吃这句兜底，哭脸、怒脸、
        # 委屈脸在视频阶段被统一改回微笑（用户反馈"该悲伤的都被画成微笑"）。
        # 兜底必须是"几乎不动"，而不是"微笑"。
        if motion:
            beat = motion
            tail = ("Natural weight and timing, small secondary motion in clothes and "
                    "hair, slow soft camera push-in.")
        else:
            beat = ("the characters stay in their current poses and only breathe, blink "
                    "and make tiny hand or head movements")
            tail = "Very subtle motion only; do not invent new actions or new props."
        if strict:
            # 构图本身就是剧情（背对窗户的孤独、面对面吵架、单人搭积木），
            # 让 i2v 自由发挥只会把故事改掉。这类镜头只允许"活着"，不允许重排。
            beat = ("the character keeps exactly the same pose and stays where they are, "
                    "only breathing, blinking and making tiny natural movements")
            tail = ("Camera stays locked, no push-in, no reframing. Do not turn the "
                    "character around, do not change which way they face, do not add or "
                    "remove anyone.")
        return ("Animate this children's picture-book illustration into a gentle "
                "animated scene. Keep exactly the same characters (same faces, "
                "hairstyles, clothing colors), the same watercolor art style, the same "
                "background, the same framing, and the same number of people, animals "
                "and props as the first frame. Do not add or remove any character. "
                # 表情是逐帧最容易被"美化"的地方：只要求"保持一致"，不写 smile 这个词，
                # 避免否定句反而把微笑带进画面。
                "Keep every character's face exactly as drawn in the first frame: same "
                "eyebrows, same eyes, same mouth shape and same mouth corners. The "
                "expression must stay unchanged for the whole shot. "
                # 朝向也必须锁：第 8 页原画是背对镜头站在窗边，模型一"转头"就
                # 变成面对观众，孤独感没了，还会顺手补一个人物陪她。
                "Keep the same camera angle and the same body orientation as the first "
                "frame: do not spin the character around to face the camera, do not "
                "change their pose or their position in the room."
                f"{only_one} "
                # 第 12 页关键帧曾出现三只手；i2v 也会在动起来时"顺手补一只手"。
                # 这里和生图一样把每个人的两只手锁死，且用正向描述（否定句
                # 反而会把"多一只手"画出来）。
                "Each child keeps exactly the same two arms and two hands as drawn in "
                "the first frame, both attached to the shoulders and doing the same "
                "thing; no third hand, no extra arm and no detached hand appears. "
                f"One clear continuous action: {beat}. {tail} "
                f"{count_lock}"
                "No on-screen graphics or captions.")
    # 原画直通：画面里本来就印着英文/中文正文，只许"活着"，不许改字，更不许
    # 把剧情文本当成字幕写上去。**绝不把 event 拼进提示词**——实测中文
    # narrative_event 会被 i2v 画成画面中部的白色黑边字幕，且否定句"no captions"
    # 对它无效，反而诱发文字。事件只用于时间轴/问答，不用于生成视频。
    return ("Keep this exact children's book illustration unchanged and fully in frame, "
            "with all four corners visible. Only very subtle natural motion: characters "
            "blink and breathe slightly, soft light shimmer. Keep every printed letter "
            "and word exactly as drawn: do not redraw, erase, change or add any text. "
            "Do not add any new words, letters, captions, subtitles, labels or "
            "on-screen graphics anywhere in the picture.")


def clip_key(page) -> str:
    """片段标识。普通页 pNNN；拆出来的独立镜头 pNNNa / pNNNb。"""
    return str(getattr(page, 'clip_key', '') or f"p{int(page.page_no):03d}")


def _clip_target(out_dir: Path, key: str) -> Path:
    d = out_dir / 'clips'
    d.mkdir(parents=True, exist_ok=True)
    return d / f'{key}.mp4'


def generate(page, shot: Dict, keyframe: Path, out_dir: Path,
             fallback: str = "kenburns", prev_tail: Optional[Path] = None) -> Optional[Path]:
    """单页生成（保留的简单入口，内部复用批处理）。"""
    return generate_batch([(page, shot, keyframe)], out_dir, fallback=fallback).get(clip_key(page))


def generate_batch(items: List[Tuple], out_dir: Path,
                   fallback: str = "kenburns",
                   log=print) -> Dict:
    """items: [(page, shot, keyframe), ...] -> {clip_key: clip_path}

    先并发提交全部任务，再并发轮询；出队即下载。未成功的页按 fallback 兜底。
    为兼容旧的按页号取值的调用方，普通页同时保留 int 页号作别名。
    """
    results: Dict = {}
    gen = _get_generator()
    tasks: List[Tuple] = []
    if gen is not None:
        # 让客户端把「为什么失败」写进编排轨迹，而不是只 print 在控制台
        gen.logger = log
        gen.fatal_error = None

    if gen is not None and hasattr(gen, "submit") and hasattr(gen, "poll"):
        for page, shot, keyframe in items:
            if getattr(gen, "fatal_error", None):
                break  # 账号级不可用：再逐页重试只是白等
            if shot.get("no_i2v"):
                # 数学启蒙页（"三块、四块、五块"）的核心信息是可数数量。
                # 实测 i2v 会重排画面：9 块画成 10 块、皱眉改成笑、室内换成草地，
                # 提示词写"保持首帧"也压不住。这类页直接走本地缓慢推拉，
                # 画面 100% 等于已核对过的关键帧，数字绝不会错。
                log(f"[videogen] {clip_key(page)} 标记 no_i2v：跳过图生视频，"
                    f"改用关键帧推拉（保数字准确）")
                continue
            b64 = _encode(keyframe)
            if not b64:
                continue
            rid = None
            # 连发 27 条会被上游按分钟限流打回（429 IPM limit reached），
            # 所以提交之间留间隔，并做短退避重试；409/5xx 的偶发失败也能救回来。
            for attempt in range(3):
                try:
                    rid = gen.submit(_ascii_prompt(_prompt(shot)),
                                     image_ref=f"data:image/png;base64,{b64}")
                except Exception as e:
                    log(f"[videogen] 第{page.page_no}页提交异常: {e}")
                    rid = None
                if rid:
                    break
                if getattr(gen, "fatal_error", None):
                    break
                time.sleep(3 + attempt * 4)
            if rid:
                tasks.append((page, rid, keyframe))
            elif not getattr(gen, "fatal_error", None):
                log(f"[videogen] 第{page.page_no}页提交三次均失败，稍后走兜底")
            time.sleep(0.8)

    fatal = getattr(gen, "fatal_error", None) if gen is not None else None
    if fatal:
        log(f"[videogen] 图生视频不可用，整本改走 {fallback}：{fatal}")

    if tasks:
        log(f"[videogen] 已提交 {len(tasks)} 条图生视频任务，并行等待出队（最长 "
            f"{getattr(gen, 'max_wait_s', 0) // 60} 分钟）")

        def _worker(item):
            page, rid, keyframe = item
            key = clip_key(page)
            try:
                url = gen.poll(rid)
                if url:
                    target = _clip_target(out_dir, key)
                    tmp = target.with_suffix('.dl.mp4')
                    if gen._download(url, str(tmp)):
                        # 上游 i2v 常把竖版原页非等比拉成 16:9 横版（人物被拉宽）。
                        # 下载后立刻按原页比例压回：画面比例永远由原书页图决定，
                        # 检索 / 热点 / 高亮层只是透明叠加，不参与也无权改动。
                        ref = image_size(keyframe)
                        if ref:
                            restore_clip_aspect(tmp, ref)
                        tmp.replace(target)
                        log(f'[videogen] {key} 出队完成（真实图生视频）')
                        return key, target
            except Exception as e:
                log(f'[videogen] {key} 生成异常: {e}')
            return key, None

        workers = max(1, min(len(tasks), config.video_parallel))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for key, path in pool.map(_worker, tasks):
                if path:
                    results[key] = path
                    if len(key) == 4 and key.startswith('p') and key[1:].isdigit():
                        results[int(key[1:])] = path   # 兼容旧的 int 页号取值

    # 兜底：没拿到真视频的页走本地动效，保证整本不断档
    degraded: List[str] = []
    for page, shot, keyframe in items:
        key = clip_key(page)
        if key in results:
            continue
        target = _clip_target(out_dir, key)
        if fallback == "static":
            clip = _static_clip(keyframe, target)
        else:
            clip = _kenburns_clip(keyframe, target, duration=shot.get("duration_s", 6))
        if clip:
            results[key] = clip
            if len(key) == 4 and key.startswith('p') and key[1:].isdigit():
                results[int(key[1:])] = clip
            degraded.append(key)
            if not fatal:
                log(f"[videogen] 第{page.page_no}页降级为 {fallback}（真图生视频未就绪）")
    if degraded and fatal:
        # 整本同一原因时只汇总一条，别把轨迹刷成 N 行
        log(f"[videogen] {len(degraded)} 页降级为 {fallback}（统一原因：{fatal}）")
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
