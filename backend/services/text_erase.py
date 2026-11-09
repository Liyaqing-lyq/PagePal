"""擦掉页面上的印刷文字，避免图生图把正文抄成"假字"。

绘本原页几乎都印着正文（有的还是整段排在内框里）。生成阶段是以页图
/角色参考图作为初始化图做图生图（strength 0.65），模型会把这些字
重画成似是而非的乱码——笔画是对的，字是错的，出现在画面中间很扎眼。

所以在把图送进模型之前，先用 OCR 框把字抹平：框内填成周围一圈的中位
色，再叠一点模糊后的原图纹理，边缘羽化，接缝看不出来。模型没有字可
抄，也就不会画出假字。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Iterable, List, Optional, Sequence, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from backend import config

PAD = 8          # 文字框外扩：盖住笔画抗锯齿的灰边
RING = 14        # 取底色用的外圈宽度
FEATHER = 6      # 贴回时的羽化半径
_SAFE = re.compile(r'[^0-9A-Za-z_\-\u4e00-\u9fff]+')


def _blocks_of(page) -> List[Tuple[float, float, float, float]]:
    """从 PageData.ocr_blocks 取出 [x, y, w, h]（像素）。"""
    boxes: List[Tuple[float, float, float, float]] = []
    for b in getattr(page, "ocr_blocks", None) or []:
        bbox = b.get("bbox") if isinstance(b, dict) else getattr(b, "bbox", None)
        if not bbox or len(bbox) < 4:
            continue
        try:
            x, y, w, h = (float(v) for v in bbox[:4])
        except (TypeError, ValueError):
            continue
        if w <= 1 or h <= 1:
            continue
        boxes.append((x, y, w, h))
    return boxes


def erase(img: Image.Image, boxes: Sequence[Tuple[float, float, float, float]],
          pad: int = PAD) -> Image.Image:
    """把 boxes 里的文字抹成底色，保持周围纹理。"""
    base = img.convert("RGB")
    W, H = base.size
    out = base.copy()
    for x, y, w, h in boxes:
        # OCR 的框只卡住字身，撇捺、字头和抗锯齿灰边都露在框外；横向放宽 3%、
        # 纵向放宽 32%（行距一般有 40% 的余量），否则会留下一圈淡淡的"鬼影"。
        ex, ey = max(pad, int(w * 0.03)), max(pad, int(h * 0.32))
        x0 = max(0, int(x) - ex)
        y0 = max(0, int(y) - ey)
        x1 = min(W, int(x + w) + ex)
        y1 = min(H, int(y + h) + ey)
        if x1 - x0 < 6 or y1 - y0 < 6:
            continue
        # 框外一圈的中位色当底色（内框常是米色底，比框内平均色更稳）
        ring = base.crop((max(0, x0 - RING), max(0, y0 - RING),
                          min(W, x1 + RING), min(H, y1 + RING)))
        color = np.median(np.asarray(ring).reshape(-1, 3), axis=0)
        # 只补"字"，不铺满整块：和底色差得远的像素才当墨迹，这样
        # 文字框的描边、框里的装饰小图都不会被抹掉。
        crop = np.asarray(base.crop((x0, y0, x1, y1))).astype("int16")
        dist = np.abs(crop - color.reshape(1, 1, 3)).sum(axis=2)
        ink = (dist > 40).astype("uint8") * 255
        mask = (Image.fromarray(ink, "L")
                .filter(ImageFilter.MaxFilter(7))       # 外扩 3px，吃掉抗锯齿灰边
                .filter(ImageFilter.GaussianBlur(1.6))) # 羽化接缝
        patch = Image.new("RGB", (x1 - x0, y1 - y0), tuple(int(v) for v in color))
        out.paste(patch, (x0, y0), mask)
    return out


def _cache_path(book_id: str, image_path: Path) -> Path:
    stem = _SAFE.sub("_", image_path.stem)[:40] or "page"
    return config.OUTPUT_DIR / book_id / "pages_clean" / f"{stem}.png"


def clean_page(page) -> Path:
    """返回去字版页图（有缓存就直接用），没有文字就返回原图。"""
    src = Path(getattr(page, "image_path", "") or "")
    if not src.exists():
        return src
    book_id = getattr(page, "book_id", "") or src.parent.parent.name
    boxes = _blocks_of(page)
    if not boxes:
        return src
    dst = _cache_path(book_id, src)
    if dst.exists() and dst.stat().st_mtime >= src.stat().st_mtime:
        return dst
    try:
        with Image.open(src) as im:
            cleaned = erase(im, boxes)
        dst.parent.mkdir(parents=True, exist_ok=True)
        cleaned.save(dst)
        return dst
    except Exception:
        return src


def _blocks_from_structured(image_path: Path) -> List[Tuple[float, float, float, float]]:
    """给只有路径、没有 PageData 的地方（例如历史书重跑）用。"""
    book_dir = image_path.parent.parent
    struct_dir = book_dir / "structured"
    if not struct_dir.exists():
        return []
    for f in sorted(struct_dir.glob("page_*.json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        if Path(d.get("image_path", "")).name != image_path.name:
            continue
        return _blocks_of(type("P", (), {"ocr_blocks": d.get("ocr_blocks") or []})())
    return []


def clean_if_page(path) -> Path:
    """传进来的若是某本书的原页图，就换成去字版；否则原样返回。

    原页不一定都放在 pages/ 下（老书有 samples/、甚至散落在根目录），
    所以按"output/<book>/…/<file>" 的结构判断，再用 structured 里的
    image_path 反查这块图对应哪一页。
    """
    p = Path(path)
    if not p.is_absolute():            # 老书里存的是 "samples\page1.png" 这种相对路径
        hits = [c for c in config.OUTPUT_DIR.glob(f"*/{p.as_posix()}") if c.exists()]
        if hits:
            p = hits[0]
    if not p.exists():
        return p
    book_dir = p.parent.parent
    try:
        if not book_dir.is_dir() or not (book_dir / "structured").is_dir():
            return p
    except OSError:
        return p
    book_id = book_dir.name
    dst = _cache_path(book_id, p)
    if dst.exists() and dst.stat().st_mtime >= p.stat().st_mtime:
        return dst
    boxes = _blocks_from_structured(p)
    if not boxes:
        return p
    try:
        with Image.open(p) as im:
            cleaned = erase(im, boxes)
        dst.parent.mkdir(parents=True, exist_ok=True)
        cleaned.save(dst)
        return dst
    except Exception:
        return p


def has_text(page) -> bool:
    return bool(_blocks_of(page))
