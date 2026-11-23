"""PDF 拆页：出版社/赛题给的绘本素材常是 PDF，而冷链路只吃页图。

所以把 PDF 在「导入」这一层就渲染成按页序命名的 PNG，后面理解/生成/合成
完全不用改。渲染用 pypdfium2（比 Poppler 好装，Windows 上纯 wheel）。

约定：
- 默认 150 DPI，长边压到 1600 —— 和 scripts/split_pdf.py 保持一致，
  再大只会拖慢 OCR 且容易触发 ONNX 内存问题。
- 页序靠文件名里的数字，配 _natural_key 排序，page10 不会跑到 page2 前面。
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import List

MAX_LONG_SIDE = 1600
DEFAULT_DPI = 150


def is_pdf(path: Path) -> bool:
    return Path(path).suffix.lower() == ".pdf"


def natural_key(path: Path):
    """page2.png 排在 page10.png 前面（字符串排序会反过来，10 页以上必错）。"""
    return [int(t) if t.isdigit() else t.lower()
            for t in re.split(r"(\d+)", Path(path).stem)]


def _safe_stem(name: str, limit: int = 24) -> str:
    s = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", "_", name).strip("_")
    return (s or "pdf")[:limit]


def split(pdf_path: Path, out_dir: Path, prefix: str = "page",
          dpi: int = DEFAULT_DPI) -> List[Path]:
    """把 PDF 每页渲染成 PNG，返回生成的文件列表（已按页序）。

    调用方负责保证 out_dir 存在；prefix 用来避免多份 PDF 互相覆盖。
    """
    try:
        import pypdfium2 as pdfium
    except ImportError as e:  # pragma: no cover - 只在没装依赖时触发
        raise RuntimeError(
            "缺少 PDF 拆页依赖 pypdfium2，请先执行："
            "pip install pypdfium2"
        ) from e

    from PIL import Image

    pdf_path = Path(pdf_path)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    try:
        doc = pdfium.PdfDocument(str(pdf_path))
    except Exception as e:  # 加密/损坏/不是 PDF
        raise RuntimeError(f"打不开这个 PDF（{pdf_path.name}）：{e}") from e

    try:
        total = len(doc)
        made: List[Path] = []
        for i in range(total):
            page = doc[i]
            bitmap = page.render(scale=dpi / 72.0)
            img = bitmap.to_pil()
            long_side = max(img.size)
            if long_side > MAX_LONG_SIDE:
                ratio = MAX_LONG_SIDE / long_side
                img = img.resize((max(1, int(img.width * ratio)),
                                  max(1, int(img.height * ratio))),
                                 Image.LANCZOS)
            dst = out_dir / f"{prefix}{i + 1:03d}.png"
            img.save(dst, "PNG")
            made.append(dst)
        return made
    finally:
        try:
            doc.close()
        except Exception:
            pass


def split_uploads(pdf_paths: List[Path], out_dir: Path) -> List[Path]:
    """一次导入里可能有多份 PDF：单份用 page001 起名，多份加文件名前缀。"""
    pdf_paths = [Path(p) for p in pdf_paths]
    out: List[Path] = []
    multi = len(pdf_paths) > 1
    for pdf in pdf_paths:
        prefix = f"{_safe_stem(pdf.stem)}_p" if multi else "page"
        out += split(pdf, out_dir, prefix=prefix)
    return out
