#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把绘本页渲染成「角色动画」：角色层独立表演，背景与文字完全静止。

路线说明（这条是最终路线，不要退回整页推拉）：
    第一版  整页静态图裁切推拉 —— 动的还是那张纸，用户否掉。
    第二版  分镜特写 —— 镜头在切，但每帧还是纸的裁切，仍是静态图。
    本  版  先把每个角色抠成独立 alpha 层（sprites.py），把纸面补成背景板，
            再让角色按叙事事件做有语义的动作（actor.py：跳跃/摇摆/点头/
            转身/呼吸），背景板与文字层固定不动。

为什么文字一定不会乱、不会动：
    文字属于背景板（plate），plate 一次性缩放到画布后**不再变换**；
    角色层是单独抠出来的 alpha 图，只叠加在 plate 之上。
    两层的像素从不互相搬动，所以不存在重影/错位/文字漂移。

输出规格不变（1280x720 / 25fps / yuv420p / libx264），可直接进 compose 的 xfade。
抠图失败的页自动退回第二版的整页镜头，保证不断档。
"""

import json
import subprocess
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import cv2
import numpy as np

from backend.agents.generation import actor, director, sprites as sprites_mod
from backend.services.media import ffmpeg_exe

CANVAS_W, CANVAS_H, FPS = 1280, 720, 25
PAGE_FILL = 0.94
CUT_FADE = 0.18
PLATE_FILL = 0.96           # 背景板占画布比例


def _field(obj, name, default=None):
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def imread(path) -> Optional[np.ndarray]:
    try:
        data = np.fromfile(str(path), dtype=np.uint8)
        if data.size == 0:
            return None
        return cv2.imdecode(data, cv2.IMREAD_COLOR)
    except Exception:
        return None


def _blur_bg(im: np.ndarray) -> np.ndarray:
    bg = cv2.resize(im, (CANVAS_W, CANVAS_H), interpolation=cv2.INTER_AREA)
    bg = cv2.GaussianBlur(bg, (0, 0), 30)
    return (bg * 0.5).astype(np.uint8)


# ---------------------------------------------------------------- 画布布局

def _plate_layout(pw: int, ph: int) -> Tuple[float, int, int, int, int]:
    """背景板在画布上的缩放与落位。返回 (scale, ox, oy, dw, dh)。"""
    s = min(CANVAS_W / pw, CANVAS_H / ph) * PLATE_FILL
    dw, dh = max(1, int(pw * s)), max(1, int(ph * s))
    return s, (CANVAS_W - dw) // 2, (CANVAS_H - dh) // 2, dw, dh


# ---------------------------------------------------------------- 角色动画渲染

def _render_cutout(im: np.ndarray, plate: np.ndarray, sps: List,
                   kind: str, duration: float, target: Path,
                   log=print, plan_sink: Optional[List[Dict]] = None,
                   page_no: int = 0) -> bool:
    """背景板静止 + 角色层动作，逐帧编码。"""
    ph, pw = im.shape[:2]
    s, ox, oy, dw, dh = _plate_layout(pw, ph)

    # 背景板一次性缩放，之后不再变换 → 文字绝对静止
    plate_c = cv2.resize(plate, (dw, dh), interpolation=cv2.INTER_AREA)
    backdrop = _blur_bg(im)

    # 角色 sprite 也缩放到画布尺度，记录脚底锚点（画布坐标）
    actors = []
    for i, sp in enumerate(sps):
        sh_, sw_ = sp.rgba.shape[:2]
        tw, th = max(1, int(sw_ * s)), max(1, int(sh_ * s))
        rgba = cv2.resize(sp.rgba, (tw, th), interpolation=cv2.INTER_AREA)
        cxy = (ox + sp.anchor[0] * pw * s, oy + sp.anchor[1] * ph * s)
        actors.append({"rgba": rgba, "cx": cxy[0], "cy": cxy[1],
                       "phase": 0.62 * i, "name": sp.name})

    if plan_sink is not None:
        plan_sink.append({
            "page_no": page_no,
            "mode": "cutout",
            "event": "",
            "action": kind,
            "duration_s": round(duration, 2),
            "characters": [{"name": a["name"],
                            "anchor": [round(a["cx"]), round(a["cy"])],
                            "size": [a["rgba"].shape[1], a["rgba"].shape[0]]}
                           for a in actors],
        })

    frames = max(1, int(round(FPS * duration)))
    cmd = [ffmpeg_exe(), "-y", "-f", "rawvideo", "-pix_fmt", "bgr24",
           "-s", f"{CANVAS_W}x{CANVAS_H}", "-r", str(FPS), "-i", "-",
           "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
           "-pix_fmt", "yuv420p", str(target)]
    proc = None
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE,
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
        for fi in range(frames):
            t = fi / FPS
            canvas = backdrop.copy()
            canvas[oy:oy + dh, ox:ox + dw] = plate_c
            for a in actors:
                pose = actor.act(kind, t, duration, phase=a["phase"], scale_px=1.0)
                actor.draw_shadow(canvas, a["cx"] + pose.dx, a["cy"],
                                  a["rgba"].shape[1], lift=max(0.0, -pose.dy))
                actor.compose_sprite(canvas, a["rgba"],
                                     a["cx"] + pose.dx, a["cy"] + pose.dy, pose)
            proc.stdin.write(canvas.tobytes())
        proc.stdin.close()
        rc = proc.wait()
        return rc == 0 and target.exists() and target.stat().st_size > 0
    except Exception as e:
        log(f"[animator] cutout 渲染失败：{type(e).__name__}: {e}")
        if proc:
            try:
                proc.kill()
            except Exception:
                pass
        if target.exists():
            try:
                target.unlink()
            except OSError:
                pass
        return False


# ---------------------------------------------------------------- 旧版分镜（兜底）

def _page_layout(pw: int, ph: int) -> Tuple[int, int, int, int]:
    s = min(CANVAS_W / pw, CANVAS_H / ph) * PAGE_FILL
    dw, dh = max(1, int(pw * s)), max(1, int(ph * s))
    return (CANVAS_W - dw) // 2, (CANVAS_H - dh) // 2, dw, dh


def _crop_patch(im: np.ndarray, cx: float, cy: float,
                vw: float, vh: float) -> np.ndarray:
    w = max(2, int(round(vw)))
    h = max(2, int(round(vh)))
    return cv2.getRectSubPix(im, (w, h), (float(cx), float(cy)))


def _page_frame(im: np.ndarray, bg: np.ndarray, shot, lt: float) -> np.ndarray:
    ph, pw = im.shape[:2]
    x, y, dw, dh = _page_layout(pw, ph)
    _, _, _, _, z = director.shot_state(shot, lt)
    patch = _crop_patch(im, pw / 2, ph / 2, pw / z, ph / z)
    page = cv2.resize(patch, (dw, dh), interpolation=cv2.INTER_AREA if z <= 1.02
                      else cv2.INTER_CUBIC)
    frame = bg.copy()
    frame[y:y + dh, x:x + dw] = page
    return frame


def _close_frame(im: np.ndarray, shot, lt: float) -> np.ndarray:
    ph, pw = im.shape[:2]
    x0, y0, x1, y1, z = director.shot_state(shot, lt)
    cx, cy = (x0 + x1) / 2 * pw, (y0 + y1) / 2 * ph
    vw = (x1 - x0) * pw / z
    vh = (y1 - y0) * ph / z
    patch = _crop_patch(im, cx, cy, vw, vh)
    interp = cv2.INTER_AREA if (vw > CANVAS_W and vh > CANVAS_H) else cv2.INTER_CUBIC
    frame = cv2.resize(patch, (CANVAS_W, CANVAS_H), interpolation=interp)
    scale = vw / CANVAS_W
    if scale > 1.45:
        blur = cv2.GaussianBlur(frame, (0, 0), 1.1)
        frame = cv2.addWeighted(frame, 1.28, blur, -0.28, 0)
    return frame


def _render_shots(im: np.ndarray, page, duration: float, target: Path,
                  log=print, plan_sink: Optional[List[Dict]] = None) -> bool:
    """第二版分镜渲染，作为抠图失败时的兜底。"""
    ph, pw = im.shape[:2]
    src = _field(page, "image_path", "") or ""
    sw, sh = (pw, ph)
    shots = director.plan(page, duration, sw, sh, log=log)
    total = sum(s.dur for s in shots)
    frames = max(1, int(round(FPS * total)))
    bg = _blur_bg(im)
    if plan_sink is not None:
        plan_sink.append({
            "page_no": _field(page, "page_no", 0),
            "mode": "shots",
            "duration_s": round(total, 2),
            "event": (_field(page, "narrative_event", "") or "")[:120],
            "shots": [{"kind": s.kind, "label": s.label, "camera": s.camera,
                       "dur": round(s.dur, 2),
                       "view": [round(v, 4) for v in s.view]} for s in shots],
        })
    cmd = [ffmpeg_exe(), "-y", "-f", "rawvideo", "-pix_fmt", "bgr24",
           "-s", f"{CANVAS_W}x{CANVAS_H}", "-r", str(FPS), "-i", "-",
           "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
           "-pix_fmt", "yuv420p", str(target)]
    proc = None
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE,
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
        prev_frame = None
        idx, acc, fade_left = 0, 0.0, 0.0
        for fi in range(frames):
            t = fi / FPS
            while idx < len(shots) - 1 and t >= acc + shots[idx].dur:
                acc += shots[idx].dur
                idx += 1
                fade_left = CUT_FADE
            shot = shots[idx]
            lt = min(t - acc, shot.dur)
            frame = (_page_frame(im, bg, shot, lt) if shot.kind == "page"
                     else _close_frame(im, shot, lt))
            if fade_left > 0 and prev_frame is not None:
                a = fade_left / CUT_FADE
                frame = cv2.addWeighted(prev_frame, a, frame, 1 - a, 0)
                fade_left = max(0.0, fade_left - 1.0 / FPS)
            prev_frame = frame
            proc.stdin.write(frame.tobytes())
        proc.stdin.close()
        rc = proc.wait()
        return rc == 0 and target.exists() and target.stat().st_size > 0
    except Exception as e:
        log(f"[animator] 分镜渲染失败：{type(e).__name__}: {e}")
        if proc:
            try:
                proc.kill()
            except Exception:
                pass
        return False


# ---------------------------------------------------------------- 对外入口

def render_page(page, duration: float, keyframe: Path, target: Path, log=print,
                plan_sink: Optional[List[Dict]] = None) -> bool:
    im = imread(keyframe)
    if im is None:
        log(f"[animator] 第{_field(page, 'page_no', '?')}页读不到关键帧，跳过")
        return False

    ph, pw = im.shape[:2]
    src = _field(page, "image_path", "") or ""
    # OCR / VLM 坐标在 page.image_path 上；关键帧尺寸应与之一致
    sw, sh = pw, ph

    event = (_field(page, "narrative_event", "") or "") + " " + \
            (_field(page, "ocr_text", "") or "")
    kind = director.detect_camera(event)

    # 1) 优先尝试角色抠像动画
    sps: List = []
    try:
        bands = director.text_bands(page, sw, sh)
        chars = _field(page, "characters", None) or []
        sps = sprites_mod.extract_sprites(
            im, _field(page, "image_regions", None) or [], bands,
            max_sprites=3, expected_chars=len(chars) or 0, char_names=chars)
    except Exception as e:
        log(f"[animator] 第{_field(page,'page_no','?')}页抠图异常：{type(e).__name__}: {e}")
        sps = []

    if sps:
        plate = sprites_mod.clean_plate(im, sps)
        ok = _render_cutout(im, plate, sps, kind, duration, target,
                            log=log, plan_sink=plan_sink,
                            page_no=int(_field(page, "page_no", 0) or 0))
        if ok:
            log(f"[animator] 第{_field(page,'page_no','?')}页：{len(sps)} 个角色抠像动画（{kind}）")
            return True
        log(f"[animator] 第{_field(page,'page_no','?')}页 cutout 失败，退回分镜")

    return _render_shots(im, page, duration, target, log=log, plan_sink=plan_sink)


def generate_batch(items: List[Tuple], out_dir: Path,
                   log=print, resume: bool = False) -> Dict[int, Path]:
    """items: [(page, shot, keyframe), ...] -> {page_no: clip_path}

    与 videogen.generate_batch 同签名、同输出规格，流水线里可直接替换。
    纯本地渲染，不调用任何付费 API；单页失败自动退回 Ken Burns 保证不断档。
    resume=True 时复用已存在的片段（中途中断后接着出，不用从第一页重来）。
    """
    from backend.agents.generation.videogen import _kenburns_clip, _clip_target

    results: Dict[int, Path] = {}
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    plan_dump: List[Dict] = []
    for page, shot, keyframe in items:
        no = int(_field(page, "page_no", 0) or 0)
        target = _clip_target(out_dir, no)
        dur = float(_field(shot, "duration_s", 6) or 6.0)
        if resume and target.exists() and target.stat().st_size > 0:
            results[no] = target
            log(f"[animator] 第{no}页已有片段（{dur:.1f}s），复用")
            continue
        if render_page(page, dur, Path(keyframe), target, log=log,
                       plan_sink=plan_dump):
            results[no] = target
            log(f"[animator] 第{no}页完成（{dur:.1f}s）")
        else:
            clip = _kenburns_clip(Path(keyframe), target, duration=dur)
            if clip:
                results[no] = clip
                log(f"[animator] 第{no}页降级为 kenburns")
    if plan_dump:
        for d in plan_dump:
            if d.get("page_no") == 0:
                d["page_no"] = plan_dump.index(d) + 1
        try:
            (out_dir / "shot_plan.json").write_text(
                json.dumps(plan_dump, ensure_ascii=False, indent=1), encoding="utf-8")
        except Exception:
            pass
    return results
