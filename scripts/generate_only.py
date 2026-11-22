"""从已有结构化产物继续跑生成阶段（跳过内容理解）。

用途：理解阶段最慢（每页一次 VL 调用），改画面/配音/时长时不该重跑理解。
     python -m scripts.generate_only <book_id>
环境变量：
     KEYFRAME_MODE=original  关键帧直接用原画（多宫格绘本必须这么跑）
"""

import json
import os
import sys
from datetime import datetime
from pathlib import Path

# 线程数必须先钉住，再 import 数值库
for _k in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_k, "1")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import config
from backend.orchestrator.pipeline import ColdPipeline
from backend.orchestrator.trace import TraceBus
from backend.schemas import PageData
from backend.storage.store import Store


def _natural(path: Path):
    import re
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", path.stem)]


def main(book_id: str):
    out_dir = config.OUTPUT_DIR / book_id
    struct_dir = out_dir / "structured"
    files = sorted(struct_dir.glob("page_*.json"), key=_natural)
    if not files:
        sys.exit(f"没有结构化产物: {struct_dir}")

    allowed = set(PageData.model_fields)
    pages = []
    for f in files:
        data = json.loads(f.read_text(encoding="utf-8"))
        pages.append(PageData(**{k: v for k, v in data.items() if k in allowed}))
    pages.sort(key=lambda p: p.page_no)
    print(f"[generate_only] {book_id}: {len(pages)} 页，"
          f"KEYFRAME_MODE={os.environ.get('KEYFRAME_MODE', '(default)')}")

    pipeline = ColdPipeline(TraceBus())

    # 页图收进 output/<book>/pages：媒体接口只开放 output 目录，
    # 原图留在 test_books 下前端取不到（高亮/识别都会 404）。
    staged = pipeline._stage_pages([Path(p.image_path) for p in pages], out_dir)
    for p, s in zip(pages, staged):
        p.image_path = str(s)
    for f, p in zip(files, pages):
        data = json.loads(f.read_text(encoding="utf-8"))
        data["image_path"] = p.image_path
        f.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")

    cards = pipeline.build_memory(book_id, pages)
    print(f"[generate_only] 角色卡 {len(cards)} 张")

    bible = pipeline.bible.load(book_id)
    segments = pipeline.generate(book_id, pages, cards, bible, out_dir,
                                 narrator_voice=None)
    pipeline.index.rebuild(book_id, segments)
    print(f"[generate_only] 生成 {len(segments)} 段")

    raw_title = getattr(bible, "title", None) or book_id
    Store(config.DATA_DIR).upsert_book({
        "book_id": book_id,
        "name": str(raw_title).split("\n")[0].strip()[:24] or book_id,
        "pages": len(pages),
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "out_dir": str(out_dir),
    })

    final = out_dir / "final.mp4"
    print(f"[generate_only] 成片: {final} {'存在' if final.exists() else '缺失'}")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("用法: python -m scripts.generate_only <book_id>")
    main(sys.argv[1])
