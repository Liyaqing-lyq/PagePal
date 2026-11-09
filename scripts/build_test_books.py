"""把 test_books/ 下的绘本跑一遍冷链路，用于压测与找 bug。

用法：
    python scripts/build_test_books.py              # 跑全部
    python scripts/build_test_books.py 红气球        # 只跑一本

每本书单独 try/except：一本失败不影响后面的书，失败原因打印并写进
eval/build_test_books.log。
"""

import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.orchestrator.pipeline import ColdPipeline   # noqa: E402

BOOKS = {
    "小刺猬的伞": "test_hedgehog",
    "小雨滴旅行记": "test_raindrop",
    "红气球": "test_balloon",
}

LOG = ROOT / "eval" / "build_test_books.log"


def main():
    only = sys.argv[1] if len(sys.argv) > 1 else ""
    LOG.parent.mkdir(exist_ok=True)
    lines = []

    def log(msg):
        print(msg, flush=True)
        lines.append(msg)

    for name, bid in BOOKS.items():
        if only and only not in (name, bid):
            continue
        folder = ROOT / "test_books" / name
        pages = sorted(folder.glob("*.png"))
        if not pages:
            log(f"[skip] {name}: 没有页面图片")
            continue

        log(f"\n===== {name} ({bid}) {len(pages)} 页 =====")
        t0 = time.time()
        try:
            res = ColdPipeline().run(bid, pages)
            log(f"[ok] {name}: {res}")
        except Exception:
            log(f"[FAIL] {name}\n{traceback.format_exc()}")
        log(f"[time] {name}: {time.time() - t0:.1f}s")

    LOG.write_text("\n".join(lines), encoding="utf-8")
    print(f"\n日志：{LOG}")


if __name__ == "__main__":
    main()
