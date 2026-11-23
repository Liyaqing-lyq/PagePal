#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""验证 Qwen-Image-Edit 能否承担「角色提取 / 背景去除」。

两个实验：
  char  —— 输入角色区域，输出「纯白底全身立绘」，再本地抠白底得 alpha
  plate —— 输入整页，输出「移掉角色的干净背景板」

为什么要试这条：纯 OpenCV 在水彩多格页上抠不出干净人形（实测连通域全粘成一块），
但图生图模型擅长「保持画风提取主体」。如果这条路能走通，角色就成了真正的
独立资产，可以在干净背景上做骨骼动画。

用法：
    ./.venv/Scripts/python.exe -m scripts.probe_character --book book_e317cdf3 --page 2 --crop 0.0,0.0,0.62,1.0
"""

import argparse
import base64
import io
import json
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import cv2  # noqa: E402
import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402

from backend import config  # noqa: E402

API = "https://api.siliconflow.cn/v1/images/generations"
MODEL = "Qwen/Qwen-Image-Edit"

PROMPT_CHAR = (
    "把画面中的两个小女孩单独提取出来，完整地画在纯白色背景上，全身都要出现在画面里，"
    "姿态保持不变。严格保持原来的卡通画风、发型、五官、衣服颜色和花纹，"
    "不要添加任何其他人物、积木、玩具或道具，不要画任何文字。"
)
PROMPT_PLATE = (
    "把画面中的所有小女孩都擦除干净，用周围的背景（桌布、积木、玩具）自然填补被擦除的区域，"
    "让画面看起来本来就没有人物。保持积木城堡、散落的玩具、桌布的颜色和印刷文字完全不变，"
    "不要新增任何内容。"
)


def imread(path):
    data = np.fromfile(str(path), dtype=np.uint8)
    return cv2.imdecode(data, cv2.IMREAD_COLOR) if data.size else None


def _datauri(pil: Image.Image) -> str:
    buf = io.BytesIO()
    pil.save(buf, "PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


def erase_ai_mark(img: Image.Image) -> Image.Image:
    arr = np.array(img.convert("RGB"))
    h, w = arr.shape[:2]
    y0, x0 = int(h * 0.86), int(w * 0.86)
    roi = arr[y0:h, x0:w]
    if roi.size == 0:
        return img
    med = np.median(roi.reshape(-1, 3), axis=0)
    diff = np.abs(roi.astype(np.int16) - med.astype(np.int16)).sum(axis=2)
    roi[diff > 18] = med.astype(np.uint8)
    arr[y0:h, x0:w] = roi
    return Image.fromarray(arr)


def edit(pil: Image.Image, prompt: str, key: str, retries: int = 2):
    size = pil.size
    payload = {"model": MODEL, "prompt": prompt, "image": _datauri(pil)}
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(
                API, data=json.dumps(payload).encode(),
                headers={"Authorization": "Bearer " + key,
                         "Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=240) as r:
                data = json.loads(r.read())
            items = data.get("images") or data.get("data") or []
            if not items:
                raise RuntimeError(str(data)[:200])
            item = items[0]
            url = item.get("url") if isinstance(item, dict) else item
            raw = urllib.request.urlopen(url, timeout=180).read()
            out = Image.open(io.BytesIO(raw)).convert("RGB")
            if out.size != size:
                out = out.resize(size, Image.LANCZOS)
            return erase_ai_mark(out)
        except Exception as e:
            print(f"  [retry {attempt}] {e}")
            if attempt >= retries:
                return None
            time.sleep(3)
    return None


def white_to_alpha(bgr: np.ndarray, thr: int = 242, feather: float = 1.0) -> np.ndarray:
    """白底抠图：只有「与画面边界连通」的白色区域算背景。

    角色身上的白色（白袜、白衣）不触边，会被正确保留。
    """
    h, w = bgr.shape[:2]
    white = (bgr.min(axis=2) > thr).astype(np.uint8)
    n, lab, stats, _ = cv2.connectedComponentsWithStats(white, 4)
    bg = np.zeros((h, w), bool)
    for i in range(1, n):
        x, y, bw, bh, _ = stats[i]
        if x == 0 or y == 0 or x + bw >= w or y + bh >= h:
            bg |= (lab == i)
    alpha = np.where(bg, 0, 255).astype(np.uint8)
    alpha = cv2.medianBlur(alpha, 5)
    return cv2.GaussianBlur(alpha, (0, 0), feather)


def checker(rgba: np.ndarray, cell: int = 20) -> np.ndarray:
    h, w = rgba.shape[:2]
    cb = np.zeros((h, w, 3), np.uint8)
    for yy in range(0, h, cell):
        for xx in range(0, w, cell):
            cb[yy:yy + cell, xx:xx + cell] = 208 if ((xx // cell + yy // cell) % 2) else 246
    a = rgba[:, :, 3:4].astype(np.float32) / 255.0
    return (rgba[:, :, :3].astype(np.float32) * a + cb.astype(np.float32) * (1 - a)).astype(np.uint8)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--book", required=True)
    ap.add_argument("--page", type=int, required=True)
    ap.add_argument("--crop", default="0.0,0.0,1.0,1.0", help="角色区域 归一化 x1,y1,x2,y2")
    ap.add_argument("--out", default="output/_check/char")
    ap.add_argument("--skip-plate", action="store_true")
    ap.add_argument("--skip-char", action="store_true")
    args = ap.parse_args()

    key = (config.text2image_api_key or "").strip()
    if not key:
        print("缺少 TEXT2IMAGE_API_KEY"); return

    src = Path("output") / args.book
    out = Path(args.out); out.mkdir(parents=True, exist_ok=True)
    cand = [src / "pages_edit" / f"page{args.page:03d}.png",
            src / "pages" / f"page{args.page:03d}.png"]
    p = next((c for c in cand if c.exists()), None)
    if p is None:
        print("找不到页图"); return
    page = imread(p)
    h, w = page.shape[:2]
    print(f"[char] 输入 {p.name} {w}x{h}")

    if not args.skip_char:
        x1, y1, x2, y2 = (float(v) for v in args.crop.split(","))
        c = page[int(y1 * h):int(y2 * h), int(x1 * w):int(x2 * w)]
        # 留白边，避免角色贴边被误删
        c = cv2.copyMakeBorder(c, 40, 40, 40, 40, cv2.BORDER_CONSTANT, value=(255, 255, 255))
        print(f"[char] 角色区域 {c.shape[1]}x{c.shape[0]}，调用 image-edit ...")
        pil = Image.fromarray(cv2.cvtColor(c, cv2.COLOR_BGR2RGB))
        t = time.time()
        res = edit(pil, PROMPT_CHAR, key)
        if res is None:
            print("[char] 失败")
        else:
            print(f"[char] 完成 {time.time()-t:.1f}s")
            arr = cv2.cvtColor(np.array(res), cv2.COLOR_RGB2BGR)
            cv2.imwrite(str(out / f"p{args.page:03d}_char_raw.png"), arr)
            alpha = white_to_alpha(arr)
            rgba = np.dstack([arr, alpha])
            cv2.imwrite(str(out / f"p{args.page:03d}_char_alpha.png"), checker(rgba))
            row = np.hstack([c, arr, checker(rgba)])
            cv2.imwrite(str(out / f"p{args.page:03d}_char_sheet.png"),
                        cv2.resize(row, (row.shape[1] // 2, row.shape[0] // 2)))

    if not args.skip_plate:
        print("[plate] 调用 image-edit 移除角色 ...")
        pil = Image.fromarray(cv2.cvtColor(page, cv2.COLOR_BGR2RGB))
        t = time.time()
        res = edit(pil, PROMPT_PLATE, key)
        if res is None:
            print("[plate] 失败")
        else:
            print(f"[plate] 完成 {time.time()-t:.1f}s")
            plate = cv2.cvtColor(np.array(res), cv2.COLOR_RGB2BGR)
            cv2.imwrite(str(out / f"p{args.page:03d}_plate.png"), plate)
            row = np.hstack([page, plate])
            cv2.imwrite(str(out / f"p{args.page:03d}_plate_sheet.png"),
                        cv2.resize(row, (row.shape[1] // 2, row.shape[0] // 2)))

    print("[char] 输出目录:", out)


if __name__ == "__main__":
    main()
