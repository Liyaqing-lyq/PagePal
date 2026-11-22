"""只重跑 OCR 并回填结构化产物，不动 VLM 描述。

用于 OCR 过滤规则升级后刷新旧产物：理解阶段里 VLM 那部分最慢，
没必要为了改清洗规则整本重跑。
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import config
from backend.agents.understanding import ocr_agent


def main(book_id: str):
    struct_dir = config.OUTPUT_DIR / book_id / "structured"
    files = sorted(struct_dir.glob("page_*.json"))
    if not files:
        sys.exit(f"没有找到结构化产物: {struct_dir}")
    for f in files:
        data = json.loads(f.read_text(encoding="utf-8"))
        img = Path(data.get("image_path") or "")
        if not img.exists():
            print(f"  跳过 {f.name}: 页图不存在 {img}")
            continue
        ocr = ocr_agent.extract(img)
        data["ocr_text"] = ocr.get("ocr_text", "")
        data["ocr_blocks"] = ocr.get("ocr_blocks", [])
        f.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        first = data["ocr_text"].replace("\n", " / ")[:60]
        print(f"  {f.name}: {len(data['ocr_blocks'])} 块 | {first}")
    print(f"[reocr] 完成 {len(files)} 页")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "jimu_tower")
