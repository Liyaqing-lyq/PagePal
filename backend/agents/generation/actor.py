#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""角色动作引擎：让抠出来的 sprite 像角色一样表演，而不是整张纸在推拉。

设计原则（对应「不要只通过液化让绘本动起来」）：
    1. 动作必须有**语义**：跳就是离地抛物线 + 落地挤压，点头就是头部单独
       上下，转身就是水平翻转，摇摆就是绕脚底旋转 —— 不是全图随机抖动。
    2. 动作作用于**角色层**，背景层与文字层完全静止。观众看到的是
       「纸面上的字一动不动，只有人被剪下来在演」，这才是提取人物。
    3. 幅度要够大才看得出：跳跃 30~50px、摇摆 ±3°、转身 180°，但都
       以**脚底锚点**为支点，保证人不会"飘在空中"。
    4. 多角色相位错开，避免整齐划一像复制粘贴。

动作由叙事事件驱动（detect_camera 的语义分类）：
    float(笑/成功)  原地摇摆 + 呼吸 + 一次轻跳
    track(跑跳)     左右走位 + 上下颠簸
    push(搭/放)     呼吸 + 点头（专注干活）
    pan(说/喊)      点头 + 轻微摇摆（在讲话）
    crash(倒/塌)    整体前倾 + 快速下沉
    reveal(看/发现) 呼吸 + 抬头
    creep(怕)       缩身 + 缓慢后移
"""

import math
from dataclasses import dataclass
from typing import Dict, Optional, Tuple

import cv2
import numpy as np


@dataclass
class Pose:
    """某一时刻角色在画布上的姿态。

    dx, dy   相对原位的位移（像素，y 向下为正）
    scale    整体缩放
    rot      绕脚底旋转（度，正=顺时针）
    sx, sy   非等比缩放（挤压/拉伸），落地时 sy<1、sx>1
    flip     1→-1 水平翻转插值（转身用）
    head_dy  头部局部上下（点头），相对 sprite 高度的比例
    """
    dx: float = 0.0
    dy: float = 0.0
    scale: float = 1.0
    rot: float = 0.0
    sx: float = 1.0
    sy: float = 1.0
    flip: float = 1.0
    head_dy: float = 0.0


def _sin(t: float, period: float, phase: float = 0.0) -> float:
    return math.sin(2 * math.pi * (t / max(1e-3, period) + phase))


def _pulse(t: float, start: float, dur_s: float) -> float:
    """0~1 的单次脉冲，用于跳跃/转身这类一次性动作。"""
    if t < start or t > start + dur_s:
        return 0.0
    x = (t - start) / max(1e-3, dur_s)
    return math.sin(math.pi * x)


def _jump(t: float, start: float, height: float, dur_s: float = 0.85
          ) -> Tuple[float, float, float]:
    """返回 (dy, sx, sy)：离地抛物线 + 起跳/落地挤压拉伸。"""
    x = (t - start) / dur_s
    if x <= 0 or x >= 1:
        return 0.0, 1.0, 1.0
    # 抛物线：y 向上 = 负
    dy = -4 * height * x * (1 - x)
    # 起跳前 15% 压扁，空中拉长，落地后 15% 再压扁
    if x < 0.14:
        k = x / 0.14
        return 0.0, 1 + 0.10 * k, 1 - 0.10 * k
    if x > 0.86:
        k = (1 - x) / 0.14
        return dy, 1 + 0.09 * k, 1 - 0.09 * k
    stretch = 1 + 0.07 * math.sin(math.pi * (x - 0.14) / 0.72)
    return dy, 2 - stretch, stretch


def _jump_cycles(t: float, period: float, height: float,
                 dur_s: float = 0.8) -> Tuple[float, float, float]:
    """周期性跳跃：每 period 秒跳一次，整段都有明显起伏。"""
    ph = t % max(0.5, period)
    return _jump(ph, 0.0, height, dur_s)


def act(kind: str, t: float, dur: float, phase: float = 0.0,
        scale_px: float = 1.0) -> Pose:
    """按动作类型给出 t 时刻的姿态。scale_px 用于把像素幅度换算到画布。

    幅度刻意做大：观众要能"一眼看出人在动"，而不是要凑近比对帧差。
    支点始终在脚底，所以大幅旋转/跳动也不会让人物飘起来。
    """
    p = Pose()
    px = scale_px
    t = t + phase * 0.9
    # 基础呼吸（小幅），保证任何时刻都不"死"
    p.scale = 1.0 + 0.016 * _sin(t, 2.2)
    p.dy = -2.2 * px * _sin(t, 2.2)

    if kind == "track":                     # 跑 / 跳 / 走：小幅走位 + 明显跳跃
        p.dx = 26 * px * _sin(t, 3.0)
        p.dy -= 13.0 * px * abs(_sin(t, 0.60))
        p.rot = 5.5 * _sin(t, 3.0)
        p.head_dy = 0.030 * _sin(t, 0.60)
        j = _jump_cycles(t, 2.2, 62 * px, 0.8)
        p.dy += j[0]; p.sx, p.sy = j[1], j[2]

    elif kind == "float":                   # 笑 / 成功 / 开心：摇摆 + 反复起跳
        p.rot = 5.0 * _sin(t, 1.9)
        p.dx = 8 * px * _sin(t, 3.8)
        p.dy -= 8.0 * px * abs(_sin(t, 1.5))
        j = _jump_cycles(t, 2.6, 56 * px, 0.85)
        p.dy += j[0]; p.sx, p.sy = j[1], j[2]
        p.head_dy = -0.028 * abs(_sin(t, 1.5))

    elif kind == "pan":                     # 说 / 喊 / 对话：点头 + 侧身摇
        p.head_dy = 0.034 * _sin(t, 0.85)
        p.rot = 2.8 * _sin(t, 2.2)
        p.dx = 6 * px * _sin(t, 2.2)

    elif kind == "push":                    # 搭 / 放 / 拼：点头 + 前后压
        p.head_dy = 0.032 * abs(_sin(t, 1.0))
        p.sy = 1.0 - 0.022 * abs(_sin(t, 1.0))
        p.rot = 2.0 * _sin(t, 2.6)
        p.dy += 3.0 * px * abs(_sin(t, 1.0))

    elif kind == "reveal":                  # 看 / 发现 / 抬头
        p.head_dy = -0.032 * abs(_sin(t, 1.3))
        p.rot = 2.4 * _sin(t, 2.6)
        p.dy -= 5.0 * px * abs(_sin(t, 1.9))

    elif kind == "crash":                   # 倒 / 塌 / 摔：前倾 + 下沉
        k = 0.6 + 0.4 * abs(_sin(t, 1.4))
        p.rot = 13 * k
        p.dy += 12 * px * k
        p.sy = 1.0 - 0.07 * k
        p.head_dy = 0.036 * k

    elif kind == "creep":                   # 怕 / 紧张：缩身 + 后移
        p.scale *= 0.96
        p.head_dy = 0.020 * _sin(t, 1.9)
        p.dx = -14 * px * abs(_sin(t, 2.6))
        p.rot = 3.0 * _sin(t, 2.6)

    # 转身：整段中段翻一次面（大幅动作，明确"角色转向"）
    if dur > 3.6:
        turn_at = dur * 0.5
        if abs(t - turn_at) < 0.32:
            p.flip = math.cos(math.pi * (t - turn_at) / 0.32)
    return p


def draw_shadow(canvas: np.ndarray, cx: float, cy: float, width: int,
                lift: float = 0.0, strength: float = 0.30) -> None:
    """在脚底画一层柔和椭圆阴影，跳起时变淡变小。

    有没有阴影，是"贴在纸上"和"站在地上"的分界。挖空角色后脚下是填充
    背景，单独一个人跳起来会显得空，加一层接地阴影立刻可信。
    """
    h, w = canvas.shape[:2]
    k = max(0.0, 1.0 - lift / max(30.0, width * 0.9))
    if k <= 0.03:
        return
    sh = np.zeros((h, w), np.float32)
    rx = max(6, int(width * 0.40))
    ry = max(4, int(width * 0.09 * (1.0 + (1.0 - k) * 0.8)))
    cv2.ellipse(sh, (int(round(cx)), int(round(cy))), (rx, ry), 0, 0, 360, 1.0, -1)
    sh = cv2.GaussianBlur(sh, (0, 0), max(3.0, width * 0.05)) * (strength * k)
    dark = canvas.astype(np.float32) * 0.70
    canvas[:] = (canvas.astype(np.float32) * (1 - sh[..., None])
                 + dark * sh[..., None]).astype(np.uint8)


def _warp_head(rgba: np.ndarray, head_y: float, head_dy: float) -> np.ndarray:
    """只让头部区域上下位移，颈部平滑过渡，避免"断头"。"""
    if abs(head_dy) < 1e-4:
        return rgba
    h, w = rgba.shape[:2]
    shift = head_dy * h
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    # 头部权重：head_y 以上为 1，往下 18% 高度内线性过渡到 0
    band = 0.18
    wgt = np.clip((head_y + band - yy / max(1, h)) / band, 0.0, 1.0)
    wgt = cv2.GaussianBlur(wgt, (0, 0), max(1.0, w * 0.02))
    map_y = yy + shift * wgt
    return cv2.remap(rgba, xx, map_y, cv2.INTER_LINEAR,
                     borderMode=cv2.BORDER_REPLICATE)


def compose_sprite(canvas: np.ndarray, rgba: np.ndarray, cx: float, cy: float,
                   pose: Pose) -> None:
    """把 sprite 按姿态画到画布上。cx,cy 是**脚底锚点**在画布上的目标坐标。

    变换顺序：把脚底锚点平移到原点 → 缩放(含水平翻转) → 旋转 → 平移到 (cx,cy)。
    以脚底为支点，旋转/缩放时人不会浮空，跳跃/摇摆看起来才像"站在地上动"。
    """
    img = _warp_head(rgba, 0.22, pose.head_dy)
    h, w = img.shape[:2]
    sx = pose.scale * pose.sx * pose.flip
    sy = pose.scale * pose.sy

    S = np.array([[sx, 0, -sx * (w / 2.0)],
                  [0, sy, -sy * float(h)]], np.float64)
    R = cv2.getRotationMatrix2D((0.0, 0.0), pose.rot, 1.0)
    R3 = np.vstack([R, [0.0, 0.0, 1.0]])
    S3 = np.vstack([S, [0.0, 0.0, 1.0]])
    T3 = np.array([[1.0, 0.0, cx], [0.0, 1.0, cy], [0.0, 0.0, 1.0]], np.float64)
    M = (T3 @ R3 @ S3)[:2]

    warped = cv2.warpAffine(img, M, (canvas.shape[1], canvas.shape[0]),
                            flags=cv2.INTER_LINEAR,
                            borderMode=cv2.BORDER_CONSTANT, borderValue=(0, 0, 0, 0))
    _alpha_blit(canvas, warped)


def _alpha_blit(canvas: np.ndarray, bgra: np.ndarray) -> None:
    """整尺寸 BGRA 叠加到 canvas（同尺寸，直接混合）。"""
    a = bgra[:, :, 3:4].astype(np.float32) / 255.0
    canvas[:] = (bgra[:, :, :3].astype(np.float32) * a
                 + canvas.astype(np.float32) * (1 - a)).astype(np.uint8)
