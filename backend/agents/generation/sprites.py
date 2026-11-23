#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把绘本页里的**每个角色**抠成独立的 alpha 图层（cutout sprite）。

这一层决定了「角色动画」是不是真的：整页静态图不论怎么裁切推拉，动的都是
那张纸；只有把角色从纸面剪下来（alpha matte）、把纸面补成干净背景板，
角色才能作为独立对象走位、跳跃、挥手、转身，背景和文字则原地不动。

为什么不能直接用 VLM 的 image_regions：
    实测 VLM 给的是"场景级"框（例如「小满」占 [0,0.1,0.5,0.9] 半页），
    一框常套住两个角色 + 一堆积木 + 桌布。GrabCut 只能分前景/背景，
    分不出"谁是谁"，抠出来是一个大团块，没法做人物动作。

本模块的实例定位（纯 OpenCV，离线零成本）：
    1. 肤色 mask + 深色头发 mask，做闭运算把脸/手臂连成"人形团"
    2. 连通域 + 面积/宽高比筛选，得到每个角色的**头部锚点**
    3. 若一团里挤了多人，按肤色水平投影的谷底再切分
    4. 以头部锚点裁一个贴合人体的紧窗口，窗口内 GrabCut 精抠
    5. 文字带内的伪种子直接丢弃（不把正文当角色）

局限（写下来避免过度承诺）：
    水彩无硬描边，角色与背景同色系时边缘会带一点背景；趴着/侧身的角色
    比例不标准。因此调用方必须允许「抠图失败 → 该页退回整页镜头」。
"""

from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

import cv2
import numpy as np

# 归一化框 / 点
BOX = Tuple[float, float, float, float]
PT = Tuple[float, float]


@dataclass
class Sprite:
    name: str
    kind: str                     # character | prop
    rgba: np.ndarray              # HxWx4（BGRA），已裁到紧包围盒
    bbox: BOX                     # 在原页里的归一化位置 x1,y1,x2,y2
    anchor: PT                    # 脚底中心（归一化），"站在地上"的基准
    head: PT = (0.5, 0.18)        # 头部中心在 sprite 内的相对位置
    score: float = 1.0

    @property
    def size(self) -> Tuple[int, int]:
        h, w = self.rgba.shape[:2]
        return w, h


def imread(path) -> Optional[np.ndarray]:
    try:
        data = np.fromfile(str(path), dtype=np.uint8)
        if data.size == 0:
            return None
        return cv2.imdecode(data, cv2.IMREAD_COLOR)
    except Exception:
        return None


def _field(obj, name, default=None):
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


# ---------------------------------------------------------------- 角色实例定位

def skin_mask(bgr: np.ndarray) -> np.ndarray:
    """水彩肤色：偏粉/橙、中高亮度，兼容红色调阴影。"""
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    m1 = cv2.inRange(hsv, (0, 24, 95), (27, 205, 255))
    m2 = cv2.inRange(hsv, (156, 20, 95), (180, 210, 255))
    return cv2.bitwise_or(m1, m2)


def hair_mask(bgr: np.ndarray) -> np.ndarray:
    """深色块（黑发），卡通角色最稳的头部锚点。"""
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    return cv2.inRange(hsv, (0, 0, 0), (180, 255, 78))


def _in_bands(pt: PT, bands: Sequence[BOX], pad: float = 0.02) -> bool:
    x, y = pt
    return any(b[0] - pad <= x <= b[2] + pad and b[1] - pad <= y <= b[3] + pad
               for b in bands)


def _split_by_projection(skin: np.ndarray, box: Tuple[int, int, int, int],
                         want: int) -> List[Tuple[int, int, int, int]]:
    """一团肤色里挤了多人时，按水平投影的谷底切成 want 份。"""
    x, y, w, h = box
    if want <= 1 or w < 40:
        return [box]
    roi = skin[y:y + h, x:x + w]
    proj = (roi > 0).sum(axis=0).astype(np.float32)
    proj = cv2.GaussianBlur(proj.reshape(1, -1), (0, 0), max(2.0, w / 28)).ravel()
    # 候选切点：避开两端，取投影局部低谷
    lo, hi = int(w * 0.25), int(w * 0.75)
    if hi <= lo:
        return [box]
    cuts = []
    seg_lo, seg_hi = 0, w
    for k in range(1, want):
        a = max(lo, int(seg_lo + (seg_hi - seg_lo) * k / want) - int(w * 0.12))
        b = min(hi, int(seg_lo + (seg_hi - seg_lo) * k / want) + int(w * 0.12))
        if b <= a:
            continue
        c = a + int(np.argmin(proj[a:b]))
        cuts.append(x + c)
    cuts = sorted(set(cuts))
    parts, prev = [], x
    for c in cuts + [x + w]:
        if c - prev >= w // (want + 1):
            parts.append((prev, y, c - prev, h))
        prev = c
    return parts or [box]


def character_seeds(page_img: np.ndarray, bands: Sequence[BOX],
                    expected: int = 0, max_seeds: int = 3) -> List[dict]:
    """定位每个角色的头部锚点，返回 [{cx,cy,hw,hh,score}]（像素坐标）。

    不依赖 VLM 框：先看肤色连通团，一团多人按投影谷底再切；
    头部取每个团上部肤色最密的一小段，抗"手臂/腿肤色"干扰。
    """
    h, w = page_img.shape[:2]
    sk = skin_mask(page_img)
    hr = hair_mask(page_img)
    # 闭运算把脸 + 手臂连成人形团，开运算去掉零碎肤色噪点
    joined = cv2.morphologyEx(sk, cv2.MORPH_CLOSE, np.ones((19, 19), np.uint8), iterations=2)
    joined = cv2.morphologyEx(joined, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8), iterations=1)
    n, labels, stats, _ = cv2.connectedComponentsWithStats(joined, 8)

    blobs = []
    for i in range(1, n):
        x, y, bw, bh, area = (int(v) for v in stats[i])
        if area < h * w * 0.004 or bh < h * 0.05 or bw < w * 0.02:
            continue
        blobs.append((x, y, bw, bh, area))
    blobs.sort(key=lambda b: -b[4])

    want = max(1, min(max_seeds, expected or 1))
    seeds: List[dict] = []
    for (x, y, bw, bh, area) in blobs[:max_seeds + 1]:
        need = 2 if (len(seeds) == 0 and want >= 2 and
                     bw > w * 0.16 and bh > 0 and
                     (bw / max(bh, 1)) > 1.5) else 1
        parts = _split_by_projection(joined, (x, y, bw, bh), need)
        for (px, py, pw, ph_) in parts:
            # 头部 = 该团上 42% 里的肤色/头发重心
            top = slice(py, py + max(8, int(ph_ * 0.42)))
            roi_sk = sk[top, px:px + pw]
            roi_hr = hr[top, px:px + pw]
            hot = ((roi_sk > 0).astype(np.float32) * 0.6 +
                   (roi_hr > 0).astype(np.float32) * 0.4)
            if hot.sum() < 20:
                continue
            ys, xs = np.where(hot > 0.25)
            hx = px + float(np.average(xs, weights=hot[ys, xs]))
            hy = py + float(np.average(ys, weights=hot[ys, xs]))
            nx, ny = hx / w, hy / h
            if _in_bands((nx, ny), bands):
                continue
            hw = max(18.0, pw * 0.55)
            hh = max(18.0, ph_ * 0.34)
            score = min(1.0, hot.sum() / max(1, pw * ph_ * 0.42) * 2.2)
            seeds.append({"cx": hx, "cy": hy, "hw": hw, "hh": hh,
                          "score": float(score), "box": (px, py, pw, ph_)})
            if len(seeds) >= want:
                break
        if len(seeds) >= want:
            break

    # 兜底：肤色完全没检出时，退回头发团（黑发最显眼）
    if not seeds:
        hn, hl, hs, _ = cv2.connectedComponentsWithStats(
            cv2.morphologyEx(hr, cv2.MORPH_CLOSE, np.ones((15, 15), np.uint8), iterations=2), 8)
        for i in range(1, hn):
            x, y, bw, bh, area = (int(v) for v in hs[i])
            if area < h * w * 0.002 or bw > w * 0.25:
                continue
            nx, ny = (x + bw / 2) / w, (y + bh / 2) / h
            if _in_bands((nx, ny), bands):
                continue
            seeds.append({"cx": x + bw / 2, "cy": y + bh * 0.6,
                          "hw": max(18.0, bw * 0.7), "hh": max(18.0, bh * 0.6),
                          "score": 0.4, "box": (x, y, bw, bh)})
            if len(seeds) >= want:
                break
    return seeds[:want]


# ---------------------------------------------------------------- 单角色抠图

def _grabcut(roi: np.ndarray, iters: int = 6) -> np.ndarray:
    h, w = roi.shape[:2]
    mask = np.full((h, w), cv2.GC_PR_BGD, np.uint8)
    mx, my = max(3, int(w * 0.13)), max(3, int(h * 0.10))
    mask[my:h - my, mx:w - mx] = cv2.GC_PR_FGD
    # 中心一小块强前景，锁住角色主体，避免被水彩浅背景吞掉
    cx0, cy0, cx1, cy1 = int(w * 0.28), int(h * 0.20), int(w * 0.72), int(h * 0.78)
    mask[cy0:cy1, cx0:cx1] = cv2.GC_FGD
    e = max(2, min(w, h) // 60)
    mask[:e, :] = cv2.GC_BGD
    mask[h - e:, :] = cv2.GC_BGD
    mask[:, :e] = cv2.GC_BGD
    mask[:, w - e:] = cv2.GC_BGD
    bgd = np.zeros((1, 65), np.float64)
    fgd = np.zeros((1, 65), np.float64)
    try:
        cv2.grabCut(roi, mask, None, bgd, fgd, iters, cv2.GC_INIT_WITH_MASK)
    except cv2.error:
        return np.zeros((h, w), np.uint8)
    return np.isin(mask, (cv2.GC_FGD, cv2.GC_PR_FGD)).astype(np.uint8) * 255


def _largest_component(fg: np.ndarray) -> np.ndarray:
    """只保留与角色主体相连的那一块前景。

    实测把 GrabCut 结果里的"碎片"一并保留，会把旁边积木、桌布边带进来，
    sprite 于是变成"人物 + 一堆道具"。这里只认最大块，并允许吸收真正
    紧贴主体（bbox 高度重叠）的小块，避免把手/脚切掉。
    """
    if fg.max() == 0:
        return fg
    fg = cv2.morphologyEx(fg, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8), iterations=1)
    fg = cv2.morphologyEx(fg, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8), iterations=2)
    n, labels, stats, _ = cv2.connectedComponentsWithStats(fg, 8)
    if n <= 1:
        return fg
    areas = stats[1:, cv2.CC_STAT_AREA]
    big = 1 + int(np.argmax(areas))
    bx, by = stats[big, cv2.CC_STAT_LEFT], stats[big, cv2.CC_STAT_TOP]
    bw, bh = stats[big, cv2.CC_STAT_WIDTH], stats[big, cv2.CC_STAT_HEIGHT]
    keep = np.zeros_like(fg)
    for i in range(1, n):
        x, y = stats[i, cv2.CC_STAT_LEFT], stats[i, cv2.CC_STAT_TOP]
        w, h = stats[i, cv2.CC_STAT_WIDTH], stats[i, cv2.CC_STAT_HEIGHT]
        area = stats[i, cv2.CC_STAT_AREA]
        if i == big:
            keep[labels == i] = 255
            continue
        # bbox 与主体高度重叠（真正紧贴的碎片）才吸收
        ix = max(0, min(x + w, bx + bw) - max(x, bx))
        iy = max(0, min(y + h, by + bh) - max(y, by))
        inter = ix * iy
        if inter > 0 and area > areas.max() * 0.04:
            keep[labels == i] = 255
    return keep


def _feather(fg: np.ndarray, sigma: float = 1.1) -> np.ndarray:
    soft = cv2.GaussianBlur(fg, (0, 0), sigma)
    grown = cv2.dilate(fg, np.ones((3, 3), np.uint8), iterations=1)
    grown = cv2.GaussianBlur(grown, (0, 0), sigma)
    return np.maximum(soft, grown)


def _fill_holes(a: np.ndarray, thr: float = 0.5) -> np.ndarray:
    """把 alpha 里「被角色自己围住」的透明洞填实。

    语义分割对白色围裙、花纹衣服、深浅同色区域常给中低概率，硬化后在
    人物身体中间留下一道贯穿的透明带；叠到背景板上就是一条背景色透过
    身体，角色一走动立刻穿帮。这些洞是闭合的（外圈全是角色像素），
    洞内 sprite 像素取的又是原图角色本身，填掉不会引入背景。
    与画布边界连通的 0 区（手臂与身体之间的开口）不会被填。
    """
    m = (a > thr).astype(np.uint8)
    if m.max() == 0:
        return a
    h, w = m.shape
    ff = m.copy()
    mask = np.zeros((h + 2, w + 2), np.uint8)
    for seed in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1)):
        if ff[seed[1], seed[0]] == 0:
            cv2.floodFill(ff, mask, seed, 1)
    holes = (1 - ff).astype(np.float32)
    return np.maximum(a, holes)


def _human_scope(fg: np.ndarray, hx: int, hy: int, hw: float) -> np.ndarray:
    """把前景收进「以头为中心的人形椭圆」，并用软边裁切。

    为什么必须做：GrabCut 会把角色身边的积木、脚下桌布一并当前景，整体
    平移时就像"一块方形贴片在动"，一眼假。人物的活动范围其实有强先验
    （头以下约 2 倍头高、左右各 1.1 倍头宽），超出这个范围的多半是道具
    和地面，用软边椭圆裁掉，只留人形。
    """
    h, w = fg.shape[:2]
    scope = np.zeros((h, w), np.float32)
    cx, cy = float(hx), float(hy + hw * 1.05)
    ax, ay = max(4, int(hw * 1.18)), max(6, int(hw * 2.05))
    cv2.ellipse(scope, (int(cx), int(cy)), (ax, ay), 0, 0, 360, 1.0, -1)
    scope = cv2.GaussianBlur(scope, (0, 0), max(2.0, hw * 0.18))
    out = fg.astype(np.float32) * scope
    return out.astype(np.uint8)


def _cut_one(page_img: np.ndarray, seed: dict,
             bands: Sequence[BOX]) -> Optional[Sprite]:
    ph, pw = page_img.shape[:2]
    hw = seed["hw"]
    # 人物窗口：宽度只留"身体+一对手臂"，不把旁边的积木/桌布圈进来。
    # 绘本角色体型多为 hw 的 2 倍宽、2.6 倍高，给到 2.15/2.75 已足够，
    # 再宽就会把道具一起抠进来（实测 cw=hw*2.7 时积木全被带走）。
    cw = min(pw * 0.34, hw * 2.15)
    ch = min(ph * 0.90, hw * 2.75)
    cx = seed["cx"]
    cy = seed["cy"] + hw * 0.86
    x1 = max(0, int(cx - cw / 2)); x2 = min(pw, int(cx + cw / 2))
    y1 = max(0, int(cy - ch / 2)); y2 = min(ph, int(cy + ch / 2))
    if x2 - x1 < 40 or y2 - y1 < 60:
        return None
    # 窗口与文字带重叠过半就上移（避免把正文吸进角色）
    if bands:
        nb = (x1 / pw, y1 / ph, x2 / pw, y2 / ph)
        ov = sum(_overlap(nb, b) for b in bands)
        if ov > 0.9:
            return None

    roi = page_img[y1:y2, x1:x2].copy()
    hx, hy = int(seed["cx"] - x1), int(seed["cy"] - y1)
    fg = _largest_component(_grabcut(roi))
    fg = _human_scope(fg, max(0, hx), max(0, hy), seed["hw"])
    ratio = float((fg > 0).mean())
    if ratio < 0.04 or ratio > 0.88:
        return None
    # 头部必须在前景里，否则多半抠错了对象
    if 0 <= hx < fg.shape[1] and 0 <= hy < fg.shape[0]:
        hy0, hy1 = max(0, hy - 8), min(fg.shape[0], hy + 8)
        hx0, hx1 = max(0, hx - 8), min(fg.shape[1], hx + 8)
        if (fg[hy0:hy1, hx0:hx1] > 0).mean() < 0.15:
            return None

    ys, xs = np.where(fg > 0)
    if not len(ys):
        return None
    tx1, ty1, tx2, ty2 = int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1
    alpha = _feather(fg)
    rgba = np.dstack([roi[ty1:ty2, tx1:tx2], alpha[ty1:ty2, tx1:tx2]])
    bx1, by1 = (x1 + tx1) / pw, (y1 + ty1) / ph
    bx2, by2 = (x1 + tx2) / pw, (y1 + ty2) / ph
    head = ((seed["cx"] - (x1 + tx1)) / max(1, tx2 - tx1),
            (seed["cy"] - (y1 + ty1)) / max(1, ty2 - ty1))
    head = (float(np.clip(head[0], 0.1, 0.9)), float(np.clip(head[1], 0.05, 0.5)))
    score = seed["score"] * (1.0 - min(0.45, abs(ratio - 0.42)))
    return Sprite(name="", kind="character", rgba=rgba,
                  bbox=(bx1, by1, bx2, by2),
                  anchor=((bx1 + bx2) / 2, by2), head=head, score=float(score))


def _overlap(a: BOX, b: BOX) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    area = max(1e-6, (a[2] - a[0]) * (a[3] - a[1]))
    return ix * iy / area


def _main_panels(page_img: np.ndarray, ratio: float = 0.35) -> List[Tuple[int, int, int, int]]:
    """找出"主画面面板"，用于排除多格页右侧小格里的连环画角色。

    多格绘本里大场景被白色分隔线切成若干格，小格角色尺寸不小、滑窗推理
    能检出来，但它们是"分镜示意图"不是本页主角，跟着做动作会很怪。
    做法：把非白像素连成块，面积接近最大块（>=35%）的才算主面板。
    """
    h, w = page_img.shape[:2]
    gray = cv2.cvtColor(page_img, cv2.COLOR_BGR2GRAY)
    nonwhite = (gray < 236).astype(np.uint8)
    n, lab, st, _ = cv2.connectedComponentsWithStats(nonwhite, 8)
    if n <= 1:
        return [(0, 0, w, h)]
    areas = sorted(((int(st[i, cv2.CC_STAT_AREA]), i) for i in range(1, n)),
                   reverse=True)
    biggest = areas[0][0]
    out: List[Tuple[int, int, int, int]] = []
    for a, i in areas:
        if a < biggest * ratio:
            break
        x, y, bw, bh = (int(v) for v in st[i, :4])
        if bw < w * 0.15 or bh < h * 0.15:
            continue
        out.append((x, y, x + bw, y + bh))
    return out or [(0, 0, w, h)]


def _person_like(roi: np.ndarray, a: np.ndarray) -> bool:
    """人形校验：挡住"气球/圆球/色块被模型当成人"这类误判。

    绘本角色几乎都有深色头发（卡通造型的头部锚点），气球、水果、色块没有。
    背影角色虽然没脸，但头发仍在，所以这条判据对背影也成立。
    """
    m = a > 0.5
    n = int(m.sum())
    if n < 400:
        return False
    hair = float((hair_mask(roi) > 0)[m].mean())
    face = float((skin_mask(roi) > 0)[m].mean())
    return hair > 0.025 or (face > 0.05 and hair > 0.008)


def _extract_by_seg(page_img: np.ndarray, bands: Sequence[BOX],
                    names: Sequence[str], want: int,
                    min_frac: float = 0.006) -> List[Sprite]:
    """语义分割路线：U2Net-human-seg 出人形 → 连通域拆实例 → 局部重推精修。

    与 GrabCut 的本质区别：模型认的是"一整个人的轮廓"，不是"前景/背景"。
    实测能把两个女孩从满地积木与桌布里剥出来，道具和文字全部排除。
    整页先做滑窗推理（原图分辨率），避免 5 倍降采样漏掉小角色和背影。
    """
    from . import human_seg

    ph, pw = page_img.shape[:2]
    p = human_seg.prob_tiled(page_img)
    m = (p > 0.5).astype(np.uint8)
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8), iterations=2)
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8), iterations=1)
    n, lab, st, _ = cv2.connectedComponentsWithStats(m, 8)

    panels = _main_panels(page_img)
    cands = []
    for i in range(1, n):
        x, y, w, h, area = (int(v) for v in st[i])
        ccx, ccy = x + w / 2, y + h / 2
        if not any(px0 <= ccx <= px1 and py0 <= ccy <= py1
                   for px0, py0, px1, py1 in panels):
            continue                                # 小格连环画里的角色不做动画
        if area < ph * pw * min_frac:              # 太小的配角不参与动画
            continue
        if h < ph * 0.05 or w < pw * 0.02:
            continue
        if area > ph * pw * 0.30:                  # 半页以上当"人"多半是误判
            continue
        cands.append((area, i, x, y, w, h))
    if not cands:
        return []
    cands.sort(key=lambda c: -c[0])

    out: List[Sprite] = []
    # 候选可能有几十上百个（彩色地面碎块、桌子纹理都会过初筛），每个都要
    # 跑一次 320 局部推理，不加闸门的话单页能拖十几分钟。只试前若干个。
    tried = 0
    max_tries = max(12, want * 8)
    for area, idx, x, y, w, h in cands:
        if len(out) >= want or tried >= max_tries:
            break
        tried += 1
        nb = (x / pw, y / ph, (x + w) / pw, (y + h) / ph)
        if bands and max((_overlap(nb, b) for b in bands), default=0.0) > 0.45:
            continue                                # 压在文字带上的多半是把字当人
        tile = human_seg.prob_tile(page_img, (x, y, x + w, y + h))
        if tile is None:
            continue
        a_roi, (tx0, ty0, tx1, ty1) = tile
        # 只认本实例的归属区，防止局部放大把隔壁角色也吸进来
        # 同一角色常被切成几块（白围裙/浅色袖子把身体断开），
        # 把中心落在本 bbox 内的邻近碎片并回来，别只留半截身子
        keep = (lab == idx)
        for j in range(1, n):
            if j == idx:
                continue
            sx, sy, sw, sh, sa = (int(v) for v in st[j])
            if sa >= area * 0.6:
                continue
            if x <= sx + sw / 2 <= x + w and y <= sy + sh / 2 <= y + h:
                keep |= (lab == j)
        own = keep.astype(np.uint8) * 255
        own = cv2.dilate(own, np.ones((21, 21), np.uint8), iterations=1)
        # 关键：bbox 内部一律放行。bbox 是"这个人的连通域框"，模型在框里
        # 认出的就是这个人；整块乘 allow 会把被白色围裙/花纹断开的那半身
        # 判成"非本实例"，角色从中间被竖着切掉一条，叠上去就是背景色。
        # 只有 pad 外扩区才用 own 约束，防止把隔壁角色吸进来。
        th, tw = ty1 - ty0, tx1 - tx0
        allow = np.ones((th, tw), np.float32)
        bx0, by0 = max(0, x - tx0), max(0, y - ty0)
        bx1, by1 = min(tw, x + w - tx0), min(th, y + h - ty0)
        if bx1 > bx0 and by1 > by0:
            own_tile = own[ty0:ty1, tx0:tx1].astype(np.float32) / 255.0
            pad = np.ones((th, tw), np.float32)
            pad[by0:by1, bx0:bx1] = 0.0
            allow = np.where(pad > 0, own_tile, 1.0)
        a = a_roi * allow
        # 概率图在 0.3~0.7 之间有大片过渡，直接当 alpha 会让角色边缘"发雾"，
        # 叠到背景板上就是一团半透明烟。压成"内部实、边缘两像素薄"。
        a = np.clip((a - 0.45) / 0.26, 0.0, 1.0)
        a = a * a * (3.0 - 2.0 * a)
        a = cv2.GaussianBlur(a, (0, 0), 0.8)
        a = np.clip(a, 0.0, 1.0)
        a = _fill_holes(a)
        if not _person_like(page_img[ty0:ty1, tx0:tx1], a):
            continue

        ys, xs = np.where(a > 0.08)
        if not len(ys) or len(ys) < ph * pw * 0.002:
            continue
        ax0, ay0 = int(xs.min()), int(ys.min())
        ax1, ay1 = int(xs.max()) + 1, int(ys.max()) + 1
        if ax1 - ax0 < 24 or ay1 - ay0 < 40:
            continue
        roi = page_img[ty0:ty1, tx0:tx1]
        rgba = np.dstack([roi[ay0:ay1, ax0:ax1],
                          (a[ay0:ay1, ax0:ax1] * 255).astype(np.uint8)])
        bx1, by1 = (tx0 + ax0) / pw, (ty0 + ay0) / ph
        bx2, by2 = (tx0 + ax1) / pw, (ty0 + ay1) / ph
        sp = Sprite(name="", kind="character", rgba=rgba,
                    bbox=(bx1, by1, bx2, by2),
                    anchor=((bx1 + bx2) / 2, by2),
                    head=(0.5, 0.16),
                    score=float(min(1.0, area / (ph * pw * 0.06))))
        if any(_overlap(sp.bbox, o.bbox) > 0.55 for o in out):
            continue
        out.append(sp)

    out.sort(key=lambda s: s.bbox[0])           # 从左到右，与 characters 顺序对齐
    for i, s in enumerate(out):
        s.name = names[i] if i < len(names) else f"角色{i + 1}"
    return out


def is_comic_page(page_img: np.ndarray) -> bool:
    """判断是否为「多格漫画页」：左右两半各自都有贯穿的横向白色分隔线。

    这类页每一格是一段独立剧情。抠走某一格里的人、其余格的人还留在纸上，
    动画时就是「一格在动、别的格全静止」，比整页静止更怪。整页退回镜头
    叙事（director 分镜）反而自然。单场景跨页（只有右半是连环小图）不算，
    因为左半没有分隔线，不影响主场景抠像。
    """
    gray = cv2.cvtColor(page_img, cv2.COLOR_BGR2GRAY)
    h, w = gray.shape
    if w < 200 or h < 200:
        return False

    def longest_gap(band: np.ndarray) -> int:
        rows = band.mean(axis=1)[int(h * 0.12):int(h * 0.88)]
        best = cur = 0
        for v in rows:
            cur = cur + 1 if v >= 0.88 else 0
            best = max(best, cur)
        return best

    scores = []
    for x0, x1 in ((0, w // 2), (w // 2, w)):
        pad = int((x1 - x0) * 0.04)
        band = (gray[:, x0 + pad:x1 - pad] > 242).astype(np.float32)
        scores.append(longest_gap(band))
    return scores[0] >= 6 and scores[1] >= 6


def extract_sprites(page_img: np.ndarray, regions: Sequence,
                    text_bands: Optional[Sequence[BOX]] = None,
                    max_sprites: int = 3, expected_chars: int = 0,
                    char_names: Optional[Sequence[str]] = None) -> List[Sprite]:
    """从一页里抠出每个角色的独立 sprite。

    优先人形语义分割（模型在则用），失败退回 GrabCut + 肤色锚点。
    这样模型缺失/加载失败时整条流水线仍能出片，只是抠图质量下降。
    """
    if page_img is None:
        return []
    if is_comic_page(page_img):
        return []                       # 多格漫画页不抠像，交给分镜镜头叙事
    ph, pw = page_img.shape[:2]
    bands = [tuple(float(v) for v in b) for b in (text_bands or [])]
    names = [str(n).strip() for n in (char_names or []) if str(n).strip()]
    # 从 regions 里补名字（VLM 常把角色名写在 name 上）
    if not names:
        for r in regions or []:
            nm = str(_field(r, "name", "") or "").strip()
            if nm and any("\u4e00" <= c <= "\u9fff" for c in nm) and len(nm) <= 6:
                names.append(nm)
    want = max(1, min(max_sprites, expected_chars or len(names) or 2))

    try:
        from . import human_seg
        if human_seg.available():
            sps = _extract_by_seg(page_img, bands, names, want)
            if sps:
                return sps
    except Exception:
        pass

    seeds = character_seeds(page_img, bands, expected=want, max_seeds=3)

    out: List[Sprite] = []
    for i, sd in enumerate(seeds):
        s = _cut_one(page_img, sd, bands)
        if s is None:
            continue
        # 与已抠 sprite 高度重叠的丢弃（同一个人被检出两次）
        if any(_overlap(s.bbox, o.bbox) > 0.72 for o in out):
            continue
        s.name = names[i] if i < len(names) else f"角色{i + 1}"
        out.append(s)
        if len(out) >= want:
            break
    return out


# ---------------------------------------------------------------- 背景板

def _diffuse_fill(img: np.ndarray, mask: np.ndarray, iters: int = 72) -> np.ndarray:
    """从洞边缘向内部做热扩散填充（在洞的 bbox 内迭代）。

    比 inpaint 更适合"挖掉一个人"这种大洞：inpaint 对巨大空洞会拉丝成糊斑，
    热扩散则把周围地面/桌布的颜色平滑推进洞里，露出时像"地面延伸"，
    不会出现一块死白。只在 bbox 内迭代，开销很小。
    """
    x, y, w, h = cv2.boundingRect(mask)
    if w <= 0 or h <= 0:
        return img
    pad = 8
    x0, y0 = max(0, x - pad), max(0, y - pad)
    x1, y1 = min(img.shape[1], x + w + pad), min(img.shape[0], y + h + pad)
    roi = img[y0:y1, x0:x1].astype(np.float32)
    m = (mask[y0:y1, x0:x1] > 0).astype(np.float32)[..., None]
    if m.sum() == 0:
        return img
    src = roi.copy()
    for _ in range(iters):
        blur = cv2.blur(roi, (5, 5))
        roi = roi * (1 - m) + blur * m
    out = img.copy()
    out[y0:y1, x0:x1] = roi.astype(np.uint8)
    return out


def _pyramid_fill(img: np.ndarray, mask: np.ndarray, levels: int = 5) -> np.ndarray:
    """多尺度填洞：缩小后洞变小，inpaint 能合理外推；再逐层放大回原图。

    为什么不用「单一中值色 + 热扩散」：角色高约 200~300px，洞太大，45 次
    扩散推不进去，洞中心永远是一块纯中值色。角色一跳起来，原位就露出一块
    死板的米白/粉色人形斑，比不动还假。金字塔在 1/16 尺寸下洞只剩十几像素，
    inpaint 能把地面、桌布的纹理和渐变带进来。
    """
    h, w = img.shape[:2]
    m = (mask > 0).astype(np.uint8) * 255
    pyr_i, pyr_m = [img], [m]
    for _ in range(max(1, levels)):
        if min(pyr_i[-1].shape[:2]) < 32:
            break
        pyr_i.append(cv2.pyrDown(pyr_i[-1]))
        pyr_m.append(cv2.resize(pyr_m[-1], (pyr_i[-1].shape[1], pyr_i[-1].shape[0]),
                                interpolation=cv2.INTER_NEAREST))
    cur = cv2.inpaint(pyr_i[-1], pyr_m[-1], 3, cv2.INPAINT_TELEA)
    for lvl in range(len(pyr_i) - 2, -1, -1):
        up = cv2.resize(cur, (pyr_i[lvl].shape[1], pyr_i[lvl].shape[0]),
                        interpolation=cv2.INTER_LINEAR)
        out = pyr_i[lvl].copy()
        mm = pyr_m[lvl] > 0
        out[mm] = up[mm]
        cur = out
    return _diffuse_fill(cur, mask, iters=30)


def clean_plate(page_img: np.ndarray, sprites: Sequence[Sprite],
                dilate_px: int = 2) -> np.ndarray:
    """把角色挖掉，补成干净背景板。

    填充用多尺度金字塔（见 `_pyramid_fill`），让洞外真实纹理向内延伸，
    而不是灌一块纯色——纯色在角色跳起/走位时一眼就露馅。
    """
    if page_img is None:
        return page_img
    ph, pw = page_img.shape[:2]
    hole = np.zeros((ph, pw), np.uint8)
    for s in sprites:
        y1, x1 = int(s.bbox[1] * ph), int(s.bbox[0] * pw)
        sh, sw = s.rgba.shape[:2]
        y2, x2 = min(ph, y1 + sh), min(pw, x1 + sw)
        m = (s.rgba[:y2 - y1, :x2 - x1, 3] > 24).astype(np.uint8) * 255
        hole[y1:y2, x1:x2] = np.maximum(hole[y1:y2, x1:x2], m)
    if hole.max() == 0:
        return page_img.copy()

    k = np.ones((dilate_px * 2 + 1, dilate_px * 2 + 1), np.uint8)
    grown = cv2.dilate(hole, k, iterations=1)
    plate = _pyramid_fill(page_img, grown)
    # 洞内部轻微柔化，去掉填充分层残留的细纹
    inside = cv2.erode(grown, np.ones((5, 5), np.uint8), iterations=1)
    soft = cv2.GaussianBlur(plate, (0, 0), 3.0)
    plate[inside > 0] = cv2.addWeighted(plate, 0.35, soft, 0.65, 0)[inside > 0]
    return plate


def debug_sheet(page_img: np.ndarray, sprites: Sequence[Sprite],
                plate: np.ndarray) -> np.ndarray:
    """调试图：左=原页，中=背景板，右=sprite 贴到棋盘格上。"""
    ph, pw = page_img.shape[:2]
    canvas = np.full((ph, pw * 3 + 24, 3), 245, np.uint8)
    canvas[:, :pw] = page_img
    canvas[:, pw + 12:pw * 2 + 12] = plate

    checker = np.zeros((ph, pw, 3), np.uint8)
    cell = 24
    for yy in range(0, ph, cell):
        for xx in range(0, pw, cell):
            checker[yy:yy + cell, xx:xx + cell] = 200 if ((xx // cell + yy // cell) % 2) else 245
    for s in sprites:
        y1, x1 = int(s.bbox[1] * ph), int(s.bbox[0] * pw)
        sh, sw = s.rgba.shape[:2]
        th, tw = min(sh, ph - y1), min(sw, pw - x1)
        if th <= 0 or tw <= 0:
            continue
        roi = checker[y1:y1 + th, x1:x1 + tw]
        a = s.rgba[:th, :tw, 3:4].astype(np.float32) / 255.0
        roi[:] = (s.rgba[:th, :tw, :3].astype(np.float32) * a
                  + roi.astype(np.float32) * (1 - a)).astype(np.uint8)
    canvas[:, pw * 2 + 24:] = checker
    return canvas
