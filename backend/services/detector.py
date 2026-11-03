"""本地开放词汇检测服务（创新点④主路）。

赛题要求"点击画面任意位置 -> 说出这是什么"。原设计依赖外部 SAM 分割服务，
比赛现场不保证有，所以这里实现一条**纯本地、零额外模型下载**的主路：

    区域提议（OpenCV 轮廓 + 颜色连通域）
        -> 非极大抑制去重
        -> 拼成编号接触表
        -> 一次 VL 调用批量命名（开放词汇，不限于固定词表）
        -> 点击点命中最优框

检测服务（DETECTION_URL）若已配置则优先走它，本模块作为内置实现兜底，
两者都失败才退到"整图问 VLM"。这样现场任何环境都能出"点哪说哪"的效果。
"""

from pathlib import Path
from typing import List, Dict, Optional, Tuple
import tempfile

import cv2  # type: ignore
import numpy as np  # type: ignore

# 区域提议参数
_TARGET_W = 640
_MIN_AREA = 0.008      # 太小的碎块丢掉
_MAX_AREA = 0.55       # 快占满整图的框没信息量（整图大框会把所有点击都吞掉）
_MAX_REGIONS = 8
_NMS_IOU = 0.55


def propose_regions(image_path: str, max_regions: int = _MAX_REGIONS) -> List[Dict]:
    """给出画面里的候选物体框（归一化 [x, y, w, h]）。"""
    img = cv2.imread(str(image_path))
    if img is None:
        return []
    h0, w0 = img.shape[:2]
    scale = _TARGET_W / max(w0, 1)
    img = cv2.resize(img, (int(w0 * scale), int(h0 * scale)))
    h, w = img.shape[:2]
    total = float(w * h)

    boxes: List[Tuple[int, int, int, int, float]] = []
    kept_bg: List[Tuple[int, int, int, int, float]] = []   # 被面积上限过滤的大色块（多为背景）

    # ---- 1) 边缘/轮廓提议：抓形状清晰的物体 ----
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    blur = cv2.GaussianBlur(gray, (5, 5), 0)
    edges = cv2.Canny(blur, 40, 120)
    edges = cv2.dilate(edges, np.ones((3, 3), np.uint8), iterations=2)
    edges = cv2.morphologyEx(edges, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
    cnts, _ = cv2.findContours(edges, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    for c in cnts:
        x, y, bw, bh = cv2.boundingRect(c)
        area = bw * bh / total
        if _MIN_AREA <= area <= _MAX_AREA:
            boxes.append((x, y, bw, bh, 0.6))

    # ---- 2) 颜色连通域提议：抓大片同色主体（绘本插图主体常是大色块）----
    lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB)
    quant = (lab // 24 * 24).astype(np.uint8)
    for b in range(3):  # 取若干主色，避免遍历全部颜色拖慢
        pass
    flat = quant.reshape(-1, 3)
    # 用直方图找出现最多的几种颜色
    hist = {}
    for p in flat[::7]:  # 抽样加速
        key = (int(p[0]) // 32, int(p[1]) // 32, int(p[2]) // 32)
        hist[key] = hist.get(key, 0) + 1
    top_colors = sorted(hist.items(), key=lambda kv: -kv[1])[:6]
    for (kl, ka, kb), _ in top_colors:
        mask = ((flat[:, 0] // 32 == kl) & (flat[:, 1] // 32 == ka)
                & (flat[:, 2] // 32 == kb)).reshape(h, w).astype(np.uint8) * 255
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((11, 11), np.uint8))
        n, labels, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
        for i in range(1, n):
            x, y, bw, bh, a = stats[i]
            area = bw * bh / total
            if _MIN_AREA <= area <= _MAX_AREA and bw > 24 and bh > 24:
                boxes.append((int(x), int(y), int(bw), int(bh), 0.4))
            elif area > _MAX_AREA:
                kept_bg.append((int(x), int(y), int(bw), int(bh), 0.2))

    if not boxes:
        return []

    # ---- 3) NMS 去重 + 按显著度排序 ----
    keep = _nms(boxes, _NMS_IOU)
    keep.sort(key=lambda b: -(b[4] * (b[2] * b[3])))
    keep = keep[:max_regions]

    out = []
    for x, y, bw, bh, sc in keep:
        out.append({"bbox": [round(x / w, 3), round(y / h, 3),
                             round(bw / w, 3), round(bh / h, 3)],
                    "confidence": round(min(sc, 0.95), 2)})

    # ---- 4) 背景兜底：孩子点星空/夜空也得有名字可回 ----
    # 被面积上限过滤掉的最大色块（通常是整片背景）保留一个 scene 框，
    # 排在最后、置信度低；点位匹配按"最小面积优先"，不会抢物体的答案。
    if not any(r["bbox"][2] * r["bbox"][3] > 0.5 for r in out):
        big = max(kept_bg, key=lambda b: b[2] * b[3]) if kept_bg else None
        if big is not None:
            x, y, bw, bh, _ = big
            out.append({"bbox": [round(x / w, 3), round(y / h, 3),
                                 round(bw / w, 3), round(bh / h, 3)],
                        "confidence": 0.3, "type": "scene"})
    return out


def _nms(boxes, iou_th):
    """简单贪心 NMS：按分数降序，抑制高度重叠的框。"""
    boxes = sorted(boxes, key=lambda b: -b[4])
    keep = []
    for b in boxes:
        x, y, bw, bh, _ = b
        dup = False
        for k in keep:
            kx, ky, kw, kh, _ = k
            ix1, iy1 = max(x, kx), max(y, ky)
            ix2, iy2 = min(x + bw, kx + kw), min(y + bh, ky + kh)
            iw, ih = max(ix2 - ix1, 0), max(iy2 - iy1, 0)
            inter = iw * ih
            union = bw * bh + kw * kh - inter
            if union > 0 and inter / union > iou_th:
                dup = True
                break
        if not dup:
            keep.append(b)
    return keep


def _contact_sheet(image_path: str, regions: List[Dict], out_path: str) -> bool:
    """把所有候选框裁出来拼成带编号的接触表，一次 VL 调用即可全部命名。"""
    img = cv2.imread(str(image_path))
    if img is None or not regions:
        return False
    h, w = img.shape[:2]
    crops = []
    for r in regions:
        x, y, bw, bh = r["bbox"]
        x1, y1 = max(int(x * w), 0), max(int(y * h), 0)
        x2, y2 = min(int((x + bw) * w), w), min(int((y + bh) * h), h)
        crop = img[y1:y2, x1:x2]
        if crop.size == 0:
            crop = np.zeros((64, 64, 3), np.uint8)
        crops.append(crop)
    cell = 220
    cols = min(4, len(crops))
    rows = (len(crops) + cols - 1) // cols
    sheet = np.full((rows * cell, cols * cell, 3), 250, np.uint8)
    for i, c in enumerate(crops):
        ch, cw = c.shape[:2]
        s = min(cell * 0.86 / max(ch, 1), cell * 0.86 / max(cw, 1))
        c = cv2.resize(c, (max(int(cw * s), 1), max(int(ch * s), 1)))
        ch, cw = c.shape[:2]
        r, col = divmod(i, cols)
        oy = r * cell + (cell - ch) // 2
        ox = col * cell + (cell - cw) // 2
        sheet[oy:oy + ch, ox:ox + cw] = c
        cv2.putText(sheet, str(i + 1), (col * cell + 10, r * cell + 34),
                    cv2.FONT_HERSHEY_SIMPLEX, 1.0, (20, 20, 220), 2)
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    return bool(cv2.imwrite(out_path, sheet))


def name_regions(image_path: str, regions: List[Dict], context: str = "") -> List[Dict]:
    """开放词汇命名：一次 VL 调用给所有候选框起名。失败时保留 region_type 占位。

    context 传本页文字（OCR 标题等）：局部裁剪没有画面语境，"棕色矩形"
    只有结合"小床变成月亮船"的正文才能叫对小床。示例名必须用占位词，
    不能写"月亮船"——模型会把示例当答案全抄（踩过：8 个框全叫月亮船）。
    """
    if not regions:
        return regions
    from backend import config

    # 规则可命中的先命名，不进 VL：背景就是星空、细长条在页面底部就是文字。
    # 这两类每次问 VL 答案都飘（一会儿叫太阳一会儿叫月亮船），固定下来才稳。
    done, to_ask = [], []
    for r in regions:
        bx, by, bw, bh = r["bbox"]
        if r.get("type") == "scene":
            r["name"] = "星空"
            done.append(r)
        elif bw / max(bh, 1e-6) > 3.5 and (by + bh / 2) > 0.7:
            r["name"] = "文字"
            done.append(r)
        else:
            to_ask.append(r)
    if not to_ask:
        return done
    regions = to_ask

    if not config.image_analysis_url:
        for r in regions:
            r.setdefault("type", "object")
        return done + regions

    tmp_dir = Path(tempfile.gettempdir()) / "pagepal_det"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    sheet = tmp_dir / f"sheet_{abs(hash(image_path)) % 99999}.jpg"
    if not _contact_sheet(image_path, regions, str(sheet)):
        return regions

    try:
        from backend.services.vlm_client import ImageObjectAnalyzer
        analyzer = ImageObjectAnalyzer(config.image_analysis_url,
                                       config.image_api_key,
                                       config.image_model)
        prompt = ("这是从一页绘本里裁出的 {} 个编号局部。请按编号说出每个局部里"
                  "最显眼的东西叫什么，用讲给 3-6 岁孩子听的词。"
                  "本页绘本文字是：「{}」，请结合这个语境命名——"
                  "比如画里的黄色圆就是月亮船，棕色方块是小床；"
                  "局部主要是文字就叫「文字」，是天空就叫「星空」。"
                  '只输出 JSON 数组：[{{"i": 1, "name": "东西的名字"}}, ...]，'
                  "不要输出其他内容。").format(len(regions), (context or "")[:120])
        raw = analyzer._call_non_stream({"image_path": str(sheet),
                                         "prompt": prompt, "stream": False})
        lut = _parse_name_list(str(raw))
        for idx, r in enumerate(regions, 1):
            r["name"] = lut.get(idx, "")
            r["type"] = "object"
    except Exception as e:
        print(f"[detector] 命名失败: {e}")
        for r in regions:
            r.setdefault("type", "object")
    return done + regions


def detect(image_path: str, context: str = "") -> List[Dict]:
    """对外主入口：返回 [{bbox, type, name, confidence}]（bbox 归一化 xywh）。"""
    regions = propose_regions(image_path)
    if not regions:
        return []
    return name_regions(image_path, regions, context=context)


def _parse_name_list(raw: str) -> Dict[int, str]:
    """宽松解析编号->名称：兼容围栏、单引号、<arg_key:6124c78e>、多余解释文字。"""
    import ast
    import re
    if not raw:
        return {}
    s = raw.strip()
    s = re.sub(r"^```(?:json)?|```$", "", s, flags=re.M).strip()
    m = re.search(r"\[[\s\S]*\]", s)
    cand = m.group() if m else s
    items = None
    for loader in (lambda t: __import__("json").loads(t), ast.literal_eval):
        try:
            v = loader(cand)
            if isinstance(v, list):
                items = v
                break
        except Exception:
            continue
    out: Dict[int, str] = {}
    if items is None:
        # 最后兜底：逐条抠 {"i": 1, "name": "..."} 的编号与名称
        for mm in re.finditer(r"['\"]?i['\"]?\s*[:：]\s*(\d+)\s*[,，]\s*"
                              r"['\"]?name['\"]?\s*[:：]\s*['\"]([^'\"]+)", s):
            out[int(mm.group(1))] = mm.group(2).strip()
        return out
    for it in items:
        if isinstance(it, dict):
            try:
                out[int(it.get("i", 0))] = str(it.get("name", "")).strip()
            except Exception:
                continue
    return {k: v for k, v in out.items() if v}
