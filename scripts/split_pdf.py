"""把比赛绘本 PDF 拆成逐页 PNG，供冷链路导入。

用法：
    python -m scripts.split_pdf "<pdf 路径>" "<输出目录>" [--dpi 150]

页序即 PDF 页序，文件名 page1.png / page2.png ...（与 test_books 下现有素材一致）。
PDF 里的页面尺寸差异较大，统一按长边 1600px 渲染，够 VLM 识别又不至于撑爆内存。
"""

import argparse
import sys
from pathlib import Path

import pypdfium2 as pdfium
from PIL import Image


def split(pdf_path: Path, out_dir: Path, dpi: int = 150) -> int:
    out_dir.mkdir(parents=True, exist_ok=True)
    doc = pdfium.PdfDocument(str(pdf_path))
    n = len(doc)
    print(f"[split_pdf] {pdf_path.name}: {n} 页 -> {out_dir}")
    for i in range(n):
        page = doc[i]
        # scale 以 72dpi 为基准，按目标 dpi 换算
        bitmap = page.render(scale=dpi / 72.0)
        img = bitmap.to_pil()
        # 长边压到 1600，避免超大图拖慢后续 OCR / VLM
        long_side = max(img.size)
        if long_side > 1600:
            ratio = 1600 / long_side
            img = img.resize((int(img.width * ratio), int(img.height * ratio)),
                             Image.LANCZOS)
        dst = out_dir / f"page{i + 1}.png"
        img.save(dst, "PNG")
        print(f"  {dst.name}  {img.width}x{img.height}")
    doc.close()
    return n


def main():
    ap = argparse.ArgumentParser(description="绘本 PDF 拆页")
    ap.add_argument("pdf", help="PDF 文件路径")
    ap.add_argument("out_dir", help="输出页图目录")
    ap.add_argument("--dpi", type=int, default=150, help="渲染 DPI，默认 150")
    args = ap.parse_args()

    pdf_path = Path(args.pdf)
    if not pdf_path.is_file():
        sys.exit(f"PDF 不存在: {pdf_path}")
    split(pdf_path, Path(args.out_dir), args.dpi)


if __name__ == "__main__":
    main()
