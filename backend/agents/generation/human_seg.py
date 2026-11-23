#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""人形语义分割：把「人」从绘本页里单独分出来（本地 ONNX 推理，零 API）。

为什么需要这一层：
    颜色分割（GrabCut / 肤色）只能回答"前景还是背景"。水彩绘本里角色手臂
    和积木、桌布**物理贴在一起、同色系、没有描边**，颜色分割必然连带，
    抠出来是"人 + 一堆道具"的团块，做角色动画就成了"一块贴片在动"。

    U2Net-human-seg 是学习过"一整个人的轮廓"的分割网络，实测能把两个
    小女孩从满地积木和桌布里精确剥出来（积木/桌布/文字/地面全部排除）。

输入 320×320 是模型固定尺寸，直接放大到整页会糊 5 倍；所以提供
`prob_tile()`：在角色 bbox 局部放大重推一次，把有效分辨率提回来。
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional, Tuple

import cv2
import numpy as np

MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)
SIZE = 320

DEFAULT_MODEL = (Path(__file__).resolve().parents[3]
                 / "models" / "u2net_human_seg.onnx")

_session = None
_session_path = ""


def available(model_path: Optional[Path] = None) -> bool:
    """模型文件在不在。不在就让调用方退回 GrabCut，不要报错中断整条流水线。"""
    return Path(model_path or DEFAULT_MODEL).exists()


def _get_session(model_path: Path):
    global _session, _session_path
    key = str(model_path)
    if _session is not None and _session_path == key:
        return _session
    import onnxruntime as ort
    _session = ort.InferenceSession(key, providers=["CPUExecutionProvider"])
    _session_path = key
    return _session


def _infer(sess, bgr: np.ndarray) -> np.ndarray:
    """返回与输入同尺寸的 0~1 人形概率图。"""
    small = cv2.resize(bgr, (SIZE, SIZE), interpolation=cv2.INTER_AREA)
    rgb = cv2.cvtColor(small, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
    x = ((rgb - MEAN) / STD).transpose(2, 0, 1)[None]
    out = sess.run(None, {sess.get_inputs()[0].name: x})[0][0][0]
    lo, hi = float(out.min()), float(out.max())
    if lo < -0.01 or hi > 1.01:          # logits 型输出才需要拉回 0~1
        out = (out - lo) / (hi - lo + 1e-8)
    out = np.clip(out, 0.0, 1.0)
    return cv2.resize(out, (bgr.shape[1], bgr.shape[0]),
                      interpolation=cv2.INTER_LINEAR)


def prob(bgr: np.ndarray, model_path: Optional[Path] = None) -> np.ndarray:
    """整页人形概率图（快速路径，细节有损失）。"""
    return _infer(_get_session(Path(model_path or DEFAULT_MODEL)), bgr)


def prob_tiled(bgr: np.ndarray, model_path: Optional[Path] = None,
               win: int = SIZE, overlap: float = 0.25) -> np.ndarray:
    """原图分辨率滑窗推理，再带权重拼接。

    为什么必须滑窗：模型固定 320×320。整页 1599×800 直接缩放 = 5 倍降采样，
    角色只剩几十像素，背影/侧身直接漏检（实测第 8 页只抠出一个气球和半个
    脑袋）。按原图 320 窗口滑动，模型看到的是"一个完整的人占满画面"，
    这正是它训练时的尺度。
    """
    ph, pw = bgr.shape[:2]
    if ph <= win and pw <= win:
        return prob(bgr, model_path)

    sess = _get_session(Path(model_path or DEFAULT_MODEL))
    step = max(48, int(win * (1 - overlap)))
    ys = list(range(0, max(1, ph - win) + 1, step))
    xs = list(range(0, max(1, pw - win) + 1, step))
    if not ys or ys[-1] != ph - win:
        ys.append(max(0, ph - win))
    if not xs or xs[-1] != pw - win:
        xs.append(max(0, pw - win))

    # 汉宁窗做权重，避免窗口边缘接缝
    w1 = np.hanning(win).astype(np.float32)
    ww = np.outer(w1, w1)
    ww = np.maximum(ww, 0.03)

    acc = np.zeros((ph, pw), np.float32)
    wgt = np.zeros((ph, pw), np.float32)
    for y in ys:
        for x in xs:
            roi = bgr[y:y + win, x:x + win]
            a = _infer(sess, roi)
            h, w = a.shape[:2]
            acc[y:y + h, x:x + w] += a * ww[:h, :w]
            wgt[y:y + h, x:x + w] += ww[:h, :w]
    return np.clip(acc / np.maximum(wgt, 1e-6), 0.0, 1.0)


def prob_tile(bgr: np.ndarray, box: Tuple[int, int, int, int],
              model_path: Optional[Path] = None,
              pad: float = 0.28) -> Optional[Tuple[np.ndarray, Tuple[int, int, int, int]]]:
    """在角色 bbox 局部放大重推，得到高分辨率 alpha。

    返回 (alpha, (x0,y0,x1,y1))，alpha 与裁出的 roi 同尺寸。
    320 的输入尺寸对小目标本身够用，但整页缩放会损失 5 倍精度，
    只把角色区域喂进去，边缘就锐得多。
    """
    ph, pw = bgr.shape[:2]
    x0, y0, x1, y1 = [int(v) for v in box]
    bw, bh = max(1, x1 - x0), max(1, y1 - y0)
    x0 = int(max(0, x0 - bw * pad))
    x1 = int(min(pw, x1 + bw * pad))
    y0 = int(max(0, y0 - bh * pad))
    y1 = int(min(ph, y1 + bh * pad))
    if x1 - x0 < 12 or y1 - y0 < 12:
        return None
    roi = bgr[y0:y1, x0:x1]
    a = _infer(_get_session(Path(model_path or DEFAULT_MODEL)), roi)
    return a, (x0, y0, x1, y1)
