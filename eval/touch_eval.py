"""触控识别准确率评测（创新点④的量化数字）。

用法：
    python eval/touch_eval.py --book book_i2v_full

题库 eval/touch_set.json：每条是人工标注的点击点位
    page   页码（samples/pageN.png 的顺序）
    x / y  归一化坐标（0~1，左上原点）
    expect 正确答案应包含的词（任一命中即算对）
    note   点位说明

走真实识别链路（touch.identify：本地检测主路 → VLM 兜底），输出
eval/touch_report.md / touch_report.json：命中率、平均/P95 耗时、来源分布。
"""

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.agents.interaction import touch            # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--book", default="book_i2v_full")
    ap.add_argument("--queries", default=str(ROOT / "eval" / "touch_set.json"))
    args = ap.parse_args()

    cases = json.loads(Path(args.queries).read_text(encoding="utf-8"))
    # 预热：真实产品里翻页时前端就会调 /api/touch/regions 预生成接触表，
    # 孩子真正点击时走缓存（0ms）。评测也按这个行为先预热再计时。
    pages = sorted({c["page"] for c in cases})
    for p in pages:
        try:
            touch.identify(args.book, p, str(ROOT / "samples" / f"page{p}.png"),
                           0.5, 0.4)
        except Exception:
            pass
    rows = []
    for c in cases:
        img = ROOT / "samples" / f"page{c['page']}.png"
        t0 = time.time()
        try:
            r = touch.identify(args.book, c["page"], str(img),
                               float(c["x"]), float(c["y"]))
            name, conf, src = r.name, r.confidence, r.source
        except Exception as e:
            name, conf, src = f"[错误] {e}", 0.0, "error"
        ms = int((time.time() - t0) * 1000)
        hit = any(w in (name or "") for w in c["expect"])
        rows.append({**c, "name": name, "confidence": round(conf, 3),
                     "source": src, "ms": ms, "hit": hit})
        print(f"  p{c['page']} ({c['x']:.2f},{c['y']:.2f}) -> {name} "
              f"[{src}] {ms}ms {'✅' if hit else '❌'}")

    n = len(rows) or 1
    lat = sorted(r["ms"] for r in rows)
    det = [r for r in rows if r["source"] == "detection"]
    report = {
        "book_id": args.book,
        "n": len(rows),
        "accuracy": round(sum(r["hit"] for r in rows) / n, 3),
        "detection_rate": round(len(det) / n, 3),
        "p50_ms": lat[len(lat) // 2] if lat else 0,
        "p95_ms": lat[max(int(len(lat) * 0.95) - 1, 0)] if lat else 0,
        "rows": rows,
    }
    (ROOT / "eval" / "touch_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        f"# 触控识别评测（{args.book}）", "",
        f"- 点位数：{report['n']}（含中心/边缘/负样本位）",
        f"- 识别准确率：**{report['accuracy']:.0%}**",
        f"- 本地检测主路占比：**{report['detection_rate']:.0%}**（其余走 VLM 兜底）",
        f"- 单点耗时 P50：**{report['p50_ms']}ms**　P95：**{report['p95_ms']}ms**",
        "", "| 页 | 点位 | 说明 | 识别结果 | 来源 | 用时 | 判定 |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        lines.append(f"| {r['page']} | ({r['x']:.2f},{r['y']:.2f}) | {r['note']} "
                     f"| {r['name']} | {r['source']} | {r['ms']}ms | "
                     f"{'✅' if r['hit'] else '❌'} |")
    (ROOT / "eval" / "touch_report.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"\n触控评测：acc={report['accuracy']} det={report['detection_rate']} "
          f"p50={report['p50_ms']}ms p95={report['p95_ms']}ms")
    print(f"报告已生成：{ROOT/'eval'/'touch_report.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
