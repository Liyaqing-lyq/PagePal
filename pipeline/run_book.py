"""冷链路 CLI：python -m pipeline.run_book <页面图片目录>
一键跑完一本绘本：理解 -> 记忆 -> 生成 -> 索引 -> 就绪。
参数：
  --book-id  指定 book_id（默认按目录名）
  --only     只跑到某阶段：understand | memory | generate
"""

import argparse
import os
import re
import sys

# 先钉住线程数再 import 任何数值库：Windows 上 ONNX/OpenBLAS 默认线程池
# 处理整页大图会内存分配失败（bad allocation），串行 OCR 用单线程即可。
for _k in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_k, "1")
from pathlib import Path

from backend import config
from backend.orchestrator.pipeline import ColdPipeline
from backend.orchestrator.trace import TraceBus
from backend.storage.store import Store


def _natural_key(p: Path):
    """按文件名里的数字排序。直接字符串排序会把 page10 排到 page2 前面，
    整本书的页序就乱了（3 页的书看不出来，10 页以上必错）。"""
    return [int(t) if t.isdigit() else t.lower()
            for t in re.split(r"(\d+)", p.stem)]


def main():
    parser = argparse.ArgumentParser(description="绘本冷链路一键生成")
    parser.add_argument("pages_dir", help="绘本页图目录（文件名排序即页序）")
    parser.add_argument("--book-id", default=None)
    parser.add_argument("--only", choices=["understand", "memory", "generate"])
    args = parser.parse_args()

    pages_dir = Path(args.pages_dir)
    if not pages_dir.is_dir():
        sys.exit(f"目录不存在: {pages_dir}")
    images = sorted([p for p in pages_dir.iterdir()
                     if p.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp")],
                    key=_natural_key)
    if not images:
        sys.exit("目录里没有页图")

    book_id = args.book_id or pages_dir.name
    bus = TraceBus()
    print(f"[run_book] {book_id}: {len(images)} 页 | trace {bus.run_id}")

    pipeline = ColdPipeline(bus)
    if args.only == "understand":
        pages = pipeline.understand(book_id, images)
        store = Store(config.DATA_DIR)
        for page in pages:
            store.save_page(book_id, page.model_dump())
        print(f"[run_book] 理解完成，结构化产物已落盘: {len(pages)} 页")
        return
    if args.only == "memory":
        pages = pipeline.understand(book_id, images)
        cards = pipeline.build_memory(book_id, pages)
        print(f"[run_book] 记忆构建完成: {len(cards)} 张角色卡 + 故事圣经")
        return

    result = pipeline.run(book_id, images)
    print(f"[run_book] 全链路完成: {result}")


if __name__ == "__main__":
    main()
