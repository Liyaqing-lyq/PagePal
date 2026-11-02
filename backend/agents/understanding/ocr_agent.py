"""OCR Agent：绘本文字提取。
优先本地 PaddleOCR（艺术字体容错好），不可用时走 VL 模型整页转写兜底。"""

from pathlib import Path
from typing import Dict

from backend import config

_paddle = None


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


def extract(image_path: Path) -> Dict:
    """返回 PageData 需要的 OCR 字段：{ocr_text, ocr_blocks}"""
    backend = config.ocr_backend
    if backend in ("auto", "paddle"):
        engine = _try_paddle()
        if engine:
            return _by_paddle(engine, image_path)
        if backend == "paddle":
            raise RuntimeError("OCR_BACKEND=paddle 但 PaddleOCR 不可用")
    return _by_vlm(image_path)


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
    return {"ocr_text": "\n".join(texts), "ocr_blocks": blocks}


def _by_vlm(image_path: Path) -> Dict:
    """VL 兜底：把整页当图看，直接转写文本。"""
    from backend.services.vlm_client import analyze_image_text
    text = analyze_image_text(image_path)
    return {"ocr_text": text, "ocr_blocks": []}
