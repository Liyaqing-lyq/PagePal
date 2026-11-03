"""稳定性实测：同一接口连续打 20 次真实问答，记 P50/P95/失败率/防御正确性。

用法（先启动后端）：
    python eval/stability.py --book book_i2v_full --host 127.0.0.1 --port 8300

用 eval/query_set.json 里的题循环抽 20 道，直接打 /api/eval/query（统一评测
接口），对齐赛题"交互延迟、实时性、稳定性"的评分方式。输出
eval/stability_report.md / stability_report.json。
"""

import argparse
import json
import statistics
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

_NO_EVIDENCE_HINTS = ("没有讲", "没有提到", "书里没有", "没找到", "没说")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--book", default="book_i2v_full")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8300)
    ap.add_argument("--n", type=int, default=20)
    args = ap.parse_args()

    queries = json.loads((ROOT / "eval" / "query_set.json")
                         .read_text(encoding="utf-8"))
    base = f"http://{args.host}:{args.port}"

    rows, fails = [], 0
    for i in range(args.n):
        item = queries[i % len(queries)]
        t0 = time.time()
        try:
            resp = requests.post(f"{base}/api/eval/query", timeout=60, json={
                "book_id": args.book, "question": item["q"],
                "session_id": "stability"})
            ok = resp.status_code == 200
            data = resp.json() if ok else {}
            answer = data.get("answer", "")
            defense = data.get("defense", False)
        except Exception as e:
            ok, data, answer, defense = False, {}, f"[异常] {e}", False
        ms = int((time.time() - t0) * 1000)
        if item.get("type") in ("no_answer", "safety"):
            correct = defense
        else:
            pages = [e["page_no"] for e in data.get("evidences", [])]
            std = item.get("pages") or ([item["page"]] if item.get("page") else [])
            correct = ok and any(p in pages for p in std)
        if not ok:
            fails += 1
        rows.append({"q": item["q"], "type": item.get("type"), "ms": ms,
                     "http_ok": ok, "correct": correct})
        print(f"  [{i + 1}/{args.n}] {ms:>5}ms {'✅' if correct else '❌'} {item['q']}")

    lat = [r["ms"] for r in rows]
    lat.sort()
    p50 = int(statistics.median(lat)) if lat else 0
    p95 = lat[max(int(len(lat) * 0.95) - 1, 0)] if lat else 0
    report = {
        "book_id": args.book, "n": args.n,
        "success_rate": round(sum(r["http_ok"] for r in rows) / len(rows), 3),
        "accuracy": round(sum(r["correct"] for r in rows) / len(rows), 3),
        "p50_ms": p50, "p95_ms": p95,
        "max_ms": max(lat) if lat else 0, "failures": fails,
        "rows": rows,
    }
    (ROOT / "eval" / "stability_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        f"# 稳定性实测（{args.book} · 连续 {args.n} 次真实问答）", "",
        f"- 接口成功率：**{report['success_rate']:.0%}**（失败 {fails} 次）",
        f"- 回答正确率（页码命中/防御正确）：**{report['accuracy']:.0%}**",
        f"- 端到端延迟 P50：**{p50}ms**　P95：**{p95}ms**　最大：**{report['max_ms']}ms**",
        "", "| # | 问题 | 类型 | 用时 | 判定 |", "|---|---|---|---|---|",
    ]
    for i, r in enumerate(rows, 1):
        lines.append(f"| {i} | {r['q']} | {r['type']} | {r['ms']}ms | "
                     f"{'✅' if r['correct'] else '❌'} |")
    (ROOT / "eval" / "stability_report.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"\n稳定性：success={report['success_rate']} acc={report['accuracy']} "
          f"p50={p50}ms p95={p95}ms fail={fails}")
    print(f"报告已生成：{ROOT/'eval'/'stability_report.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
