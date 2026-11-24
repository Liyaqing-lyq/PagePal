"""OCR Agent：绘本文字提取。
优先本地 PaddleOCR（艺术字体容错好），不可用时走 VL 模型整页转写兜底。"""

import os
import re

# Windows 上 ONNX/OpenBLAS 默认按核数开线程池，处理整页大图时会抢内存直接
# "bad allocation" / "Memory allocation failed"。本地 OCR 是串行逐页跑的，
# 限成单线程既稳又不慢。必须在 numpy/onnxruntime 初始化前设好。
for _k in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_k, "1")

from pathlib import Path
from typing import Dict

from backend import config

_paddle = None
_rapid = None

# 版面固定元素与印刷水印：不是故事正文。
# 比赛素材的每一页都压着斜向水印（"仅供第二届…创新大赛 纸书智伴赛题参赛使用，
# 请勿外传"），OCR 会把它切成一堆不完整的碎片（"请勿外""纸书""届北京市"），
# 所以关键词要按碎片粒度给，不能只写完整短语；否则碎片会被念进旁白。
_NOISE_PATTERNS = (
    r"仅供", r"请勿", r"外传", r"外肉", r"勿",           # 请勿外传（含误识）
    r"创新", r"人工智", r"智能\+", r"能\+",              # 人工智能+创新大赛
    r"纸书", r"智伴", r"赛题", r"参赛", r"赛使用", r"修赛",
    r"届北京市", r"京市", r"大学生", r"第二届", r"届北",
    r"汉字源流", r"阅读指导", r"读写练习", r"题参",
)
_NOISE_RE = re.compile("|".join(_NOISE_PATTERNS))


def _is_noise(text: str) -> bool:
    t = (text or "").replace(" ", "")
    if not t:
        return True
    if _NOISE_RE.search(t):
        return True
    if len(t) <= 1:
        # 单字碎片：水印笔画、页码、"汉字源流"的识字脚注
        return True
    # 正常文字占比过低 = OCR 噪声（"L"、"m"、"60.3"、"?" 这类）
    good = sum(1 for ch in t if ("\u4e00" <= ch <= "\u9fff") or ch.isalpha())
    return good / len(t) < 0.5


def _drop_noise(blocks: list) -> list:
    """丢掉水印块与版面栏目块；bbox 保持原样，后续高亮/查找仍按同一坐标系。"""
    return [b for b in blocks if not _is_noise(b.get("text", ""))]


def _try_paddle():
    global _paddle
    if _paddle is not None:
        return _paddle
    try:
        from paddleocr import PaddleOCR  # 本地推理，避免每次调用都联网
        _paddle = PaddleOCR(use_angle_cls=True, lang="ch", show_log=False)
    except Exception:
        _paddle = False
    return _paddle


def _try_rapid():
    """RapidOCR：onnxruntime 本地推理，无深度学习框架依赖，CPU 即可跑。"""
    global _rapid
    if _rapid is not None:
        return _rapid
    try:
        from rapidocr_onnxruntime import RapidOCR
        _rapid = RapidOCR()
    except Exception:
        _rapid = False
    return _rapid


def extract(image_path: Path) -> Dict:
    """返回 PageData 需要的 OCR 字段：{ocr_text, ocr_blocks}"""
    backend = config.ocr_backend
    if backend in ("auto", "paddle"):
        engine = _try_paddle()
        if engine:
            try:
                return _by_paddle(engine, image_path)
            except Exception as e:
                print(f"[ocr] PaddleOCR 失败: {e}")
                if backend == "paddle":
                    raise
    if backend in ("auto", "rapid", "rapidocr"):
        engine = _try_rapid()
        if engine:
            try:
                return _by_rapid(engine, image_path)
            except Exception as e:
                # ONNX 在大图上偶发 "bad allocation"，本地引擎崩了不能让整本书中断，
                # 交给 VL 整页转写兜底（慢一些，但一定有结果）。
                print(f"[ocr] RapidOCR 失败，改用 VL 转写: {e}")
                if backend in ("rapid", "rapidocr"):
                    raise
    return _by_vlm(image_path)


def _by_rapid(engine, image_path: Path) -> Dict:
    import numpy as np
    from PIL import Image

    img = Image.open(image_path).convert("RGB")
    # ONNX 检测器在原尺寸大图上会 "bad allocation"（整页跨页图 1600px 宽就可能触发），
    # 长边压到 1280 再送检；bbox 按 scale 还原回原图坐标，前端高亮仍对得上。
    scale = 1.0
    if max(img.size) > 1280:
        scale = 1280 / max(img.size)
        img = img.resize((max(1, int(img.width * scale)), max(1, int(img.height * scale))),
                         Image.LANCZOS)

    result, _ = engine(np.array(img))
    blocks, texts = [], []
    for box, text, conf in (result or []):
        if not text or float(conf) < 0.5:
            continue
        xs = [p[0] / scale for p in box]
        ys = [p[1] / scale for p in box]
        blocks.append({
            "text": text,
            "bbox": [min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)],
            "conf": round(float(conf), 3),
        })
        texts.append(text)
    blocks = _drop_noise(blocks)
    # ocr_text 是给"读"和"理解"用的：页脚出版信息、水印、页码装饰块都在这里被清掉，
    # 否则会像第 11 页那样把"中中心""X8X五"念出来。ocr_blocks 保留原样，供高亮定位。
    from backend.services.text_clean import clean_ocr
    return {"ocr_text": clean_ocr("\n".join(b["text"] for b in blocks), blocks),
            "ocr_blocks": blocks}


def _by_paddle(engine, image_path: Path) -> Dict:
    result = engine.ocr(str(image_path), cls=True)
    blocks, texts = [], []
    for line in (result or []):
        if not line:
            continue
        for item in line:
            box, (text, conf) = item[0], item[1]
            if conf < 0.5 or not text.strip():
                continue
            xs = [p[0] for p in box]
            ys = [p[1] for p in box]
            blocks.append({
                "text": text,
                "bbox": [min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)],
                "conf": round(float(conf), 3),
            })
            texts.append(text)
    blocks = _drop_noise(blocks)
    # ocr_text 是给"读"和"理解"用的：页脚出版信息、水印、页码装饰块都在这里被清掉，
    # 否则会像第 11 页那样把"中中心""X8X五"念出来。ocr_blocks 保留原样，供高亮定位。
    from backend.services.text_clean import clean_ocr
    return {"ocr_text": clean_ocr("\n".join(b["text"] for b in blocks), blocks),
            "ocr_blocks": blocks}


def _by_vlm(image_path: Path) -> Dict:
    """VL 兜底：把整页当图看，直接转写文本。"""
    from backend.services.vlm_client import analyze_image_text
    from backend.services.text_clean import clean_ocr
    text = analyze_image_text(image_path)
    return {"ocr_text": clean_ocr(text), "ocr_blocks": []}
