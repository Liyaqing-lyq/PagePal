#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""分镜导演：把一页绘本页拆成「整页 / 特写」若干镜头，按叙事事件选运镜。

为什么替换掉旧的分层做法：旧版拿 OCR 框以外的一切做局部 warp，拼音、标点、
漏检的字被反复平移再叠回原处，就长出「月月亮亮然说你」这种重影乱码；观感上
也只是整页在轻微液化，和静态绘本没本质区别。

这一版完全换掉：

  * 一个镜头 = 一次整体仿射（取景框 crop + 缩放），同一帧只重采样一次
    → 结构上不可能再出现文字重影，因为没有任何"两块内容叠在同一位置"
  * 整页镜头带着文字一起推拉（文字跟着纸面走，所以永远对得上）；
    特写镜头只取画面区，取景框被硬限制在文字带之外，压根不含文字
  * 镜头数量、取景目标、运镜方向都由 narrative_event / 正文动词决定：
    搭/放/堆 → 慢推，跑/跳/追 → 跟移，说/喊 → 两人之间横摇，
    倒/掉/塌 → 急推，看/发现/忽然 → 先拉开再收紧，笑/开心 → 轻浮
  * 镜头之间 0.18s 快速叠化，不是硬切也不是长溶解，节奏接近动画分镜

对外只暴露 plan(page, duration, pw, ph) -> List[Shot]，渲染在 animator 里做。
"""

import math
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

# 页面上文字带的最小高度（归一化），防止 OCR 只给一个很扁的框时漏掉拼音行
_MIN_BAND_H = 0.035


# ---------------------------------------------------------------- 事件 → 运镜

# 每类给 (匹配词, 运镜名, 说明)。顺序有意义：先具体、后泛化。
_CAMERA_RULES: Sequence[Tuple[str, str, str]] = (
    # 先摘掉"没倒 / 不倒 / 站稳"这类否定与结果句：分级读物里"积木城堡还没倒"
    # 是整页的情绪落点，不能被当成崩塌去急推。
    (r"没倒|不倒|没掉|没塌|没摔|站稳|稳稳|成功|搭好了|搭好啦|欢呼|胜利", "float", "稳定收束"),
    (r"(?<![没不])倒|塌|摔|散|落|翻|裂|碎", "crash", "崩塌急推"),
    (r"跑|跳|飞|追|冲|爬|走|迈|奔|躲|钻", "track", "跟移"),
    (r"说|喊|问|答|道|唱|叫|嚷|嘀咕|商量", "pan", "对话横摇"),
    (r"搭|放|堆|建|做|拼|垒|叠|按|摆|装", "push", "动作缓推"),
    (r"看|发现|出现|忽然|突然|原来|亮|光|睁|抬头", "reveal", "揭示拉推"),
    (r"笑|开心|高兴|喜欢|抱|亲|拍手", "float", "情绪轻浮"),
    (r"怕|哭|难过|担心|紧张|小心", "creep", "紧张慢移"),
)

_CAMERA_TEXT: Dict[str, str] = {
    "crash": "崩塌急推", "track": "跟移", "pan": "对话横摇",
    "push": "动作缓推", "reveal": "揭示拉推", "float": "情绪轻浮",
    "creep": "紧张慢移", "wide": "全景缓推",
}


def detect_camera(text: str) -> str:
    t = (text or "").strip()
    if not t:
        return "push"
    # 先摘掉否定与结果句："积木城堡还没倒"是分级读物的情绪落点，
    # 不能因为一个"倒"字就去急推崩塌。
    if re.search(r"(?:没|不)(?:有)?(?:倒|掉|塌|摔|散)|站稳|稳稳|搭好|成功|胜利", t):
        return "float"
    for pat, name, _ in _CAMERA_RULES:
        if re.search(pat, t):
            return name
    return "push"


# ---------------------------------------------------------------- 数据结构

@dataclass
class Shot:
    """一个镜头。

    kind  page  = 整页（含文字），用于读字与收尾
          close = 画面区特写，取景框保证不碰文字带
    view  归一化取景框 (x0, y0, x1, y1)，仅 close 使用；page 用整页
    zoom  起止缩放倍数（1.0 = 取景框原样铺满画布）
    pan   镜头内取景框中心的归一化位移 (dx, dy)，实现摇/移
    """

    kind: str
    dur: float
    view: Tuple[float, float, float, float] = (0.0, 0.0, 1.0, 1.0)
    zoom: Tuple[float, float] = (1.0, 1.0)
    pan: Tuple[float, float] = (0.0, 0.0)
    camera: str = "push"
    label: str = ""
    target: str = ""


# ---------------------------------------------------------------- 版面解析

def _num(v, default=0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def regions_norm(page, pw: float, ph: float) -> List[Dict]:
    """把 image_regions 统一成归一化 (x0, y0, x1, y1)。

    线上数据是 VLM 给的 [x0, y0, x1, y1] 归一化两点；万一上游换成
    [x, y, w, h] 也能靠 x1<x0 / y1<y0 的兜底认出来。
    """
    out = []
    for r in (getattr(page, "image_regions", None) or []):
        b = None
        if isinstance(r, dict):
            b, name = r.get("bbox"), (r.get("name") or "")
            rtype = r.get("region_type") or "object"
        else:
            b, name = getattr(r, "bbox", None), (getattr(r, "name", "") or "")
            rtype = getattr(r, "region_type", "object") or "object"
        if not b or len(b) != 4:
            continue
        x0, y0, a, c = (_num(v) for v in b)
        # 超过 1 的说明是像素坐标，按页面尺寸归一
        if max(x0, y0, a, c) > 1.5:
            x0, a = x0 / pw, a / pw
            y0, c = y0 / ph, c / ph
        x1, y1 = (a, c) if a > x0 and c > y0 else (x0 + a, y0 + c)
        x0, y0 = max(0.0, min(x0, x1)), max(0.0, min(y0, y1))
        x1, y1 = min(1.0, max(x0, x1)), min(1.0, max(y0, y1))
        if x1 - x0 < 0.02 or y1 - y0 < 0.02:
            continue
        out.append({"x0": x0, "y0": y0, "x1": x1, "y1": y1,
                    "name": str(name), "type": str(rtype)})
    return out


def text_bands(page, pw: float, ph: float) -> List[Tuple[float, float, float, float]]:
    """OCR 行聚成文字带，并向四周扩一圈，把注音/拼音行一起包进来。

    这是旧版乱码的根因：拼音在汉字上方另起一行，OCR 只框汉字，旧版只保护
    OCR 框本身，拼音就落在可动区里被平移重影。这里按"整条带宽 + 上下各
    0.9 行高"扩边，且带宽超过半个页面的直接拉成整页宽。
    """
    rows: List[List[float]] = []
    for b in (getattr(page, "ocr_blocks", None) or []):
        box = b.get("bbox") if isinstance(b, dict) else None
        if not box or len(box) != 4:
            continue
        x, y, w, h = (_num(v) for v in box)
        if max(x, y, w, h) > 1.5:            # 像素坐标 → 归一化
            x, w = x / pw, w / pw
            y, h = y / ph, h / ph
        if w <= 0 or h <= 0:
            continue
        rows.append([x, y, x + w, y + h])

    if not rows:
        # 完全没 OCR：按分级读物最常见的版式，顶部与底部各留一条安全带
        return [(0.0, 0.0, 1.0, 0.14), (0.0, 0.88, 1.0, 1.0)]

    rows.sort(key=lambda r: (r[1], r[0]))
    bands: List[List[float]] = []
    for r in rows:
        if bands and r[1] <= bands[-1][3] + 0.4 * max(_MIN_BAND_H, r[3] - r[1]):
            b = bands[-1]
            b[0], b[1] = min(b[0], r[0]), min(b[1], r[1])
            b[2], b[3] = max(b[2], r[2]), max(b[3], r[3])
        else:
            bands.append(r[:])

    out = []
    for x0, y0, x1, y1 in bands:
        # 扩边只按"一行字高"算。旧版按整条带的高度扩（多行带能扩出 0.15 页高），
        # 把本来干净的插图一起锁死，特写就无处可裁了。
        pad_y = min(0.06, max(0.028, 0.9 * (y1 - y0)))
        pad_x = pad_y * 0.8
        bx0, by0 = max(0.0, x0 - pad_x), max(0.0, y0 - pad_y)
        bx1, by1 = min(1.0, x1 + pad_x), min(1.0, y1 + pad_y)
        # 只有真的横跨整页的正文行才拉满，半页栏里的字不能连累另一半插图
        if bx1 - bx0 > 0.75:
            bx0, bx1 = 0.0, 1.0
        out.append((bx0, by0, bx1, by1))
    return out


def content_rect(bands, ph_ratio: float = 1.0) -> Tuple[float, float, float, float]:
    """画面区：整页纵向被文字带切开后，剩下的最大一段空白（归一化）。

    旧版只处理"贴顶/贴底"的文字带，跨页书里的中段文字（右下角"五块，积木城堡
    没有倒"）就漏了，画面区把字一起圈进去，特写直接把正文放大到满屏。
    """
    spans = sorted((max(0.0, y0), min(1.0, y1)) for _, y0, _, y1 in bands)
    merged: List[List[float]] = []
    for a, b in spans:
        if merged and a <= merged[-1][1] + 0.006:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])

    gaps, prev = [], 0.0
    for a, b in merged:
        if a - prev > 0.02:
            gaps.append((prev, a))
        prev = max(prev, b)
    if prev < 0.98:
        gaps.append((prev, 1.0))

    if not gaps:
        return (0.0, 0.0, 1.0, 1.0)
    a, b = max(gaps, key=lambda g: g[1] - g[0])
    if b - a < 0.28:                      # 被字切得太碎 → 退回整页，靠 close 内部避让
        return (0.0, 0.0, 1.0, 1.0)
    return (0.0, a, 1.0, b)


def free_span(bands, xa: float, xb: float, ty: float) -> Tuple[float, float]:
    """横向覆盖 [xa, xb] 的文字带之外，包含 ty 的那段最大空白（归一化 y 区间）。

    VLM 画的主体框经常一半压在正文上（比如"花花"框到左上角的四行字），
    直接按框取景就会把文字放大到满屏。这里把取景高度自动收缩到主体附近的
    无字区域，保证特写里不出现正文。
    """
    spans = sorted((b[1], b[3]) for b in bands if not (b[2] < xa or b[0] > xb))
    merged: List[List[float]] = []
    for a, b in spans:
        if merged and a <= merged[-1][1] + 0.008:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])

    top, bottom = 0.0, 1.0
    for a, b in merged:
        if b <= ty:
            top = max(top, b)
        elif a >= ty:
            bottom = min(bottom, a)
            break
        else:                              # ty 正落在字里 → 取上下更宽的一侧
            up, down = ty - a, b - ty
            return (max(0.0, a - 0.22), a) if up > down else (b, min(1.0, b + 0.22))
    return (top, bottom)


# ---------------------------------------------------------------- 取景目标

def pick_targets(page, regions: List[Dict], content: Tuple[float, ...]) -> List[Dict]:
    """按"角色优先 → 物体 → 场景"排镜头主体，同名的只留最靠中间的一个。"""
    cx0, cy0, cx1, cy1 = content
    names = [str(n) for n in (getattr(page, "characters", None) or [])]

    def score(r):
        rank = {"character": 0, "object": 1, "scene": 2}.get(r["type"], 3)
        named = 0 if (names and r["name"] in names) else 1
        # 面积过大/过小的都不适合特写
        area = (r["x1"] - r["x0"]) * (r["y1"] - r["y0"])
        size_pen = abs(area - 0.10)
        # 完全落在画面区外的剔除
        outside = not (cx0 - 0.05 <= (r["x0"] + r["x1"]) / 2 <= cx1 + 0.05
                       and cy0 - 0.05 <= (r["y0"] + r["y1"]) / 2 <= cy1 + 0.05)
        return (outside, rank, named, size_pen)

    ranked = sorted(regions, key=score)
    seen, out = set(), []
    for r in ranked:
        key = r["name"] or f'{r["x0"]:.2f},{r["y0"]:.2f}'
        if key in seen:
            continue
        seen.add(key)
        out.append(r)
        if len(out) >= 4:
            break
    return out


# ---------------------------------------------------------------- 分镜规划

def _avoid_bands(view, bands, px_ratio: float):
    """取景框定好后再查一遍：跟文字带相交就挪开；挪不开就把框缩小到空白槽。

    free_span 只保证"主体那一竖条"无字，但取景框为了凑 16:9 会横向扩出去，
    扩出去的部分可能压到隔壁的文字（多格漫画里很常见）。这里做最后一道避让，
    并且任何调整都维持 16:9，避免渲染时被拉伸。
    """
    x0, y0, x1, y1 = view
    w, h = x1 - x0, y1 - y0
    cy, cx = (y0 + y1) / 2, (x0 + x1) / 2

    def conflict(xa, xb, ya, yb):
        return any(not (bd[2] <= xa or bd[0] >= xb) and bd[1] < yb and bd[3] > ya
                   for bd in bands)

    if not conflict(x0, x1, y0, y1):
        return view

    # 1) 整体上下平移（高度不变，比例天然保持）
    best = None
    for bd in bands:
        if bd[2] <= x0 or bd[0] >= x1:
            continue
        for a, b in ((bd[3], bd[3] + h), (bd[1] - h, bd[1])):
            if a < 0 or b > 1 or conflict(x0, x1, a, b):
                continue
            d = abs((a + b) / 2 - cy)
            if best is None or d < best[0]:
                best = (d, a, b)
    if best:
        return (x0, best[1], x1, best[2])

    # 2) 缩框到某条文字带的空白侧（同时按 16:9 收宽）
    cand = []
    for bd in bands:
        for a, b in ((bd[3], y1), (y0, bd[1])):
            hh = b - a
            if hh < 0.15:
                continue
            ww = hh / px_ratio
            if ww < 0.22:
                continue
            nx0 = min(max(cx - ww / 2, 0.0), max(0.0, 1.0 - ww))
            if conflict(nx0, nx0 + ww, a, b):
                continue
            # 尽量保留原来的取景面积，别缩成一个小窗
            cand.append((hh * ww, nx0, a, nx0 + ww, b))
    if cand:
        _, nx0, a, nx1, b = max(cand, key=lambda c: c[0])
        return (nx0, a, nx1, b)
    return view


def _close_view(target: Optional[Dict], content, camera: str,
                pw: float, ph: float,
                bands=None) -> Tuple[float, float, float, float]:
    """在画面区里给主体裁一个 16:9 取景框，且尽量避开正文。

    坐标是归一化的（x 除页宽、y 除页高），所以"16:9"必须乘 pw/ph 换算，
    否则竖版页的特写会被横向压扁（上一版就是这么把小孩压成胖脸的）。

    高度不按主体框算，而是按"主体附近的无字空白"算：VLM 的主体框常常一半
    压在正文上，照框取景会把四行字放大到满屏。高度由 free_span 收缩，宽度
    再按 16:9 反推。
    """
    cx0, cy0, cx1, cy1 = content
    cw, chh = max(1e-3, cx1 - cx0), max(1e-3, cy1 - cy0)
    px_ratio = (pw / max(ph, 1)) * 9 / 16      # 归一化高 = 归一化宽 × 这个

    if target:
        tx = (target["x0"] + target["x1"]) / 2
        ty = (target["y0"] + target["y1"]) / 2
        tw, th = target["x1"] - target["x0"], target["y1"] - target["y0"]
        txa, txb = target["x0"], target["x1"]
    else:
        tx, ty = (cx0 + cx1) / 2, (cy0 + cy1) / 2
        tw, th = cw * 0.5, chh * 0.5
        txa, txb = cx0 + cw * 0.25, cx1 - cw * 0.25

    # 主体附近真正能用的无字高度
    if bands:
        free_t, free_b = free_span(bands, txa, txb, ty)
    else:
        free_t, free_b = 0.0, 1.0
    free_t, free_b = max(free_t, cy0), min(free_b, cy1)
    avail = max(0.12, free_b - free_t)

    fill = {"crash": 0.56, "reveal": 0.78, "float": 0.70, "creep": 0.62}.get(camera, 0.66)
    vh = min(avail, max(th / fill, avail * 0.62))
    vh = min(max(vh, min(avail, 0.18)), 0.92)
    vw = vh / px_ratio
    if vw > cw:                                # 宽了：以页面横向为准
        vw, vh = cw, cw * px_ratio
    if vw < tw * 1.15:                         # 主体被切：先保主体，再吃一点字边
        vw = min(tw * 1.15, cw)
        vh = vw * px_ratio
        if vh > max(avail, 0.3):               # 但别把整段正文吃进来
            vh = max(avail, 0.3)
            vw = min(vh / px_ratio, cw)
            vh = vw * px_ratio

    x0 = min(max(tx - vw / 2, cx0), max(cx0, cx1 - vw))
    y0 = min(max(ty - vh / 2, free_t), max(free_t, free_b - vh))
    y0 = min(max(y0, cy0), max(cy0, cy1 - vh))
    view = (x0, y0, min(x0 + vw, cx1), min(y0 + vh, cy1))
    if bands:
        view = _avoid_bands(view, bands, px_ratio)
    # 边界夹取可能把某一维截短，最后统一回 16:9，避免渲染时被拉伸变形
    vx0, vy0, vx1, vy1 = view
    w2, h2 = vx1 - vx0, vy1 - vy0
    if h2 < w2 * px_ratio:
        vx1 = vx0 + h2 / px_ratio
    else:
        vy1 = vy0 + w2 * px_ratio
    return (vx0, vy0, min(vx1, 1.0), min(vy1, 1.0))


def plan(page, duration: float, pw: float, ph: float,
         log=print) -> List[Shot]:
    """把一页排成镜头表。duration 是这页配音时长，镜头按它切。"""
    duration = max(1.6, min(float(duration or 6.0), 40.0))
    regions = regions_norm(page, pw, ph)
    bands = text_bands(page, pw, ph)
    content = content_rect(bands, ph / max(pw, 1))
    targets = pick_targets(page, regions, content)

    event = f'{getattr(page, "narrative_event", "") or ""} {getattr(page, "ocr_text", "") or ""}'
    camera = detect_camera(event)
    cam_cn = _CAMERA_TEXT.get(camera, camera)

    # 镜头数：太短两句读完就换会晕，太长又变回静态图
    if duration < 5.0:
        n = 2
    elif duration < 9.5:
        n = 3
    else:
        n = 4

    # 第 1 镜必须是整页：读字、建立空间关系；最后回到整页收尾
    kinds = ["page"] + ["close"] * (n - 1)
    if n >= 3:
        kinds[-1] = "page"
    # 时长权重：整页镜头给足读字时间
    weights = [1.25] + [1.0] * (n - 2) + [0.9] if n >= 3 else [1.1, 0.9]
    weights = weights[:len(kinds)]
    total_w = sum(weights)

    # 运镜：首个整页轻推，末个整页缓拉，中间特写按事件走
    shots: List[Shot] = []
    for i, kind in enumerate(kinds):
        dur = duration * weights[i] / total_w
        if kind == "page":
            first = i == 0
            z0, z1 = (1.0, 1.045) if first else (1.05, 1.0)
            label = "整页 · " + ("缓推入画" if first else "缓拉收尾")
            shots.append(Shot(kind="page", dur=dur, zoom=(z0, z1),
                              camera="wide", label=label))
            continue

        tgt = targets[min(i - 1, len(targets) - 1)] if targets else None
        view = _close_view(tgt, content, camera, pw, ph, bands)
        name = (tgt or {}).get("name") or "画面"
        # 每个特写给不同的运动方向，避免同一种漂移重复三次
        amp = 0.035
        pans = [(amp, amp * 0.4), (-amp, -amp * 0.35),
                (amp * 0.7, -amp * 0.5), (-amp * 0.6, amp * 0.5)]
        pan = pans[(i - 1) % len(pans)]
        z0, z1 = {
            "push": (1.0, 1.10), "crash": (1.12, 1.02), "track": (1.03, 1.08),
            "pan": (1.02, 1.02), "reveal": (1.12, 1.0), "float": (1.0, 1.05),
            "creep": (1.2, 1.08),
        }.get(camera, (1.0, 1.06))
        shots.append(Shot(kind="close", dur=dur, view=view, zoom=(z0, z1),
                          pan=pan if camera in ("pan", "track", "float") else (0.0, 0.0),
                          camera=camera, label=f"特写 · {name} · {cam_cn}",
                          target=name))

    log("[director] 第%s页 分镜 %d 镜（%s）：%s" % (
        getattr(page, "page_no", "?"), len(shots), cam_cn,
        " → ".join(s.label for s in shots)))
    return shots


# ---------------------------------------------------------------- 插值

def ease(x: float) -> float:
    x = max(0.0, min(1.0, x))
    return x * x * (3 - 2 * x)


def shot_state(shot: Shot, local_t: float) -> Tuple[float, float, float, float, float]:
    """返回 (view_x0, view_y0, view_x1, view_y1, zoom)。"""
    p = ease(local_t / max(shot.dur, 1e-6))
    x0, y0, x1, y1 = shot.view
    dx, dy = shot.pan
    vw, vh = x1 - x0, y1 - y0
    # 平移整体夹在页面内，别把取景框摇出纸面
    x0 = min(max(x0 + dx * p, 0.0), 1.0 - vw)
    y0 = min(max(y0 + dy * p, 0.0), 1.0 - vh)
    z = shot.zoom[0] + (shot.zoom[1] - shot.zoom[0]) * p
    return x0, y0, x0 + vw, y0 + vh, z
