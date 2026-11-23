#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""导入时自动去水印：把 scripts/dewatermark 的擦除能力包成服务层函数。

比赛素材每页都压着斜向水印，而 imagegen 的「原画直通」会优先读 pages_edit/，
所以只要导入完成后先把 pages_edit 生成出来，后面整条链路（关键帧、成片、
阅读界面取图）就都是干净的，不用再手工跑补救脚本。
"""

import base64
import io
import pathlib
from concurrent.futures import ThreadPoolExecutor

from PIL import Image

from backend import config

API = "https://api.siliconflow.cn/v1/images/generations"
MODEL = "Qwen/Qwen-Image-Edit"
PROMPT = (
    "Remove only the diagonal semi-transparent watermark text that repeats across "
    "this children's book page (it reads '仅供…创新大赛…纸书智伴…请勿外传'). "
    "Keep the illustration, every character, pose, color and composition exactly as is. "
    "Keep the printed story text unchanged. Do not add, rewrite or invent any words."
)


def erase_ai_mark(img: Image.Image) -> Image.Image:
    """抹掉 Qwen-Image-Edit 自带的浅灰「AI 生成」角标。

    角标固定叠在右下角、底色基本均匀，取该区域中位色把偏离像素填回去即可，
    不会破坏隔壁画面。
    """
    import numpy as np

    arr = np.array(img.convert("RGB"))
    h, w = arr.shape[:2]
    y0, x0 = int(h * 0.86), int(w * 0.86)
    roi = arr[y0:h, x0:w]
    med = np.median(roi.reshape(-1, 3), axis=0)
    diff = np.abs(roi.astype(np.int16) - med.astype(np.int16)).sum(axis=2)
    roi[diff > 18] = med.astype(np.uint8)
    arr[y0:h, x0:w] = roi
    return Image.fromarray(arr)


def _fingerprint(path: pathlib.Path) -> str:
    """按像素内容算指纹（不看文件名 / PNG 元数据）。

    同一份 PDF 重新上传会生成新的 book_id，本目录的 pages_edit 跟着失效；
    用内容指纹做跨任务缓存，重传 / 重跑时直接复用已擦好的页，不再重复
    调图生图接口（11 页约 4 分钟、几块钱）。
    """
    import hashlib
    with Image.open(path) as im:
        w, h = im.size
        small = im.convert("L").resize((128, 64)).tobytes()
    return hashlib.sha1(f"{w}x{h}:".encode() + small).hexdigest()[:24]


def _edit_once(img_path: pathlib.Path, api_key: str, retries: int = 2):
    """调一次图生图去水印，失败返回 None（调用方回退为原图）。"""
    import json
    import time
    import urllib.request

    src = Image.open(img_path).convert("RGB")
    size = src.size
    buf = io.BytesIO()
    src.save(buf, "PNG")
    payload = {
        "model": MODEL,
        "prompt": PROMPT,
        "image": "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode(),
    }
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(
                API, data=json.dumps(payload).encode(),
                headers={"Authorization": "Bearer " + api_key,
                         "Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=240) as r:
                data = json.loads(r.read())
            items = data.get("images") or data.get("data") or []
            if not items:
                raise RuntimeError("返回里没有图片")
            item = items[0]
            url = item.get("url") if isinstance(item, dict) else item
            raw = urllib.request.urlopen(url, timeout=180).read()
            out = Image.open(io.BytesIO(raw)).convert("RGB")
            # 编辑模型输出尺寸不固定，拉回原尺寸，OCR 框坐标才继续适用
            if out.size != size:
                out = out.resize(size, Image.LANCZOS)
            return erase_ai_mark(out)
        except Exception as e:
            if attempt >= retries:
                print(f"[dewatermark] 失败 {img_path.name}: {e}")
                return None
            time.sleep(2)
    return None


def run(book_dir: pathlib.Path, workers: int = 3, log=print) -> int:
    """为 book_dir/pages 下的 png 生成去水印版 pages_edit，返回处理页数。

    跨任务缓存：按页图像素指纹复用已擦好的结果。重传同一份 PDF 会生成新
    book_id，新目录的 pages_edit 是空的，但缓存能命中，省掉 4 分钟和整本费用。
    """
    import shutil

    src_dir = pathlib.Path(book_dir) / "pages"
    dst_dir = pathlib.Path(book_dir) / "pages_edit"
    if not src_dir.is_dir():
        return 0
    files = sorted(src_dir.glob("*.png"))
    todo = [f for f in files if not (dst_dir / f.name).exists()]
    if not todo:
        return 0

    dst_dir.mkdir(parents=True, exist_ok=True)
    cache_dir = pathlib.Path(config.OUTPUT_DIR) / "_dw_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)

    # 先串行扫缓存（只读缩略图，很快），命中的直接落盘并从待办里摘掉
    remaining, hits = [], 0
    for f in todo:
        cached = cache_dir / f"{_fingerprint(f)}.png"
        if cached.exists():
            shutil.copyfile(cached, dst_dir / f.name)
            hits += 1
        else:
            remaining.append(f)
    if hits:
        log(f"[dewatermark] 命中缓存 {hits}/{len(files)} 页，跳过图生图接口")
    todo = remaining
    if not todo:
        return hits

    key = (config.text2image_api_key or "").strip()
    if not key:
        log("[dewatermark] 没有 TEXT2IMAGE_API_KEY，跳过（画面会保留水印）")
        return hits

    def work(f: pathlib.Path) -> str:
        res = _edit_once(f, key)
        if res is None:
            # 失败就用原图，保证不断档；也不写缓存，免得以后永远用带水印的图
            Image.open(f).convert("RGB").save(dst_dir / f.name, "PNG")
            return f.name
        res.save(dst_dir / f.name, "PNG")
        try:
            shutil.copyfile(dst_dir / f.name, cache_dir / f"{_fingerprint(f)}.png")
        except OSError:
            pass
        return f.name

    log(f"[dewatermark] {len(todo)}/{len(files)} 页待擦除，并发 {workers}")
    done = 0
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for name in pool.map(work, todo):
            done += 1
            log(f"[dewatermark] {done}/{len(todo)} {name}")
    return hits + len(todo)
