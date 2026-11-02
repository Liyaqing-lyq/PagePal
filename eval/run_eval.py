"""评测适配器：把"证据链问答"的效果量化成答辩能报的数字。

用法：
    python eval/run_eval.py                 # 用内置样例题库跑当前所有书
    python eval/run_eval.py --book book_i2v_full
    python eval/run_eval.py --queries eval/query_set.json

指标：
  - 检索命中率 recall@1 / recall@3：出处里是否包含标注的"标准页码"
  - 有出处率：回答是否带「出处：第X页」
  - 幻觉防御率：无证据题是否走了"书里没提到"的降级话术（而不是编造）
  - 延迟：P50 / P95（毫秒），热链路门槛是 <2000ms
结果落到 eval/report.json 与 eval/report.md。
"""

import argparse
import json
import sys
import time
from pathlib import Path
from typing import List, Dict

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.agents.interaction import qa            # noqa: E402
from backend.storage import store                    # noqa: E402

# 内置题库：前 6 条是"书里有答案"，后 2 条是"书里没有"（测幻觉防御）
DEFAULT_QUERIES: List[Dict] = [
    {"q": "月亮船是怎么来的？", "page": 1, "type": "has_answer"},
    {"q": "小熊阿吉在银河里遇到了谁？", "page": 2, "type": "has_answer"},
    {"q": "星星鱼做了什么？", "page": 2, "type": "has_answer"},
    {"q": "月亮船最后回到哪里了？", "page": 3, "type": "has_answer"},
    {"q": "这个故事发生在什么时候？", "page": 1, "type": "has_answer"},
    {"q": "小熊阿吉的心情怎么样？", "page": 1, "type": "has_answer"},
    {"q": "书里有没有提到恐龙？", "page": None, "type": "no_answer"},
    {"q": "小熊阿吉的爸爸去哪了？", "page": None, "type": "no_answer"},
]

_NO_EVIDENCE_HINTS = ("没找到", "没有提到", "书里没有", "我没找到", "不知道", "找不到")


def _cited_pages(answer: str) -> List[int]:
    import re
    pages = []
    for m in re.finditer(r"第\s*(\d+)\s*页", answer or ""):
        pages.append(int(m.group(1)))
    return pages


def run(book_id: str, queries: List[Dict]) -> Dict:
    rows = []
    for item in queries:
        t0 = time.time()
        try:
            answer, segs = qa.answer(book_id, item["q"])
        except Exception as e:
            answer, segs = f"[错误] {e}", []
        ms = int((time.time() - t0) * 1000)
        pages = _cited_pages(answer)
        has_cite = bool(pages)
        hit1 = item.get("page") is not None and item["page"] in pages[:1]
        hit3 = item.get("page") is not None and item["page"] in pages[:3]
        if item.get("type") == "no_answer":
            # 无证据题：答对 = 走降级话术（不编造）
            correct = (not has_cite) or any(h in answer for h in _NO_EVIDENCE_HINTS)
        else:
            correct = hit3
        rows.append({"q": item["q"], "type": item.get("type"),
                     "ms": ms, "pages": pages, "has_cite": has_cite,
                     "recall@1": hit1, "recall@3": hit3, "correct": correct,
                     "answer": (answer or "")[:200], "segs": len(segs)})

    lat = sorted(r["ms"] for r in rows)
    answered = [r for r in rows if r["type"] == "has_answer"]
    noans = [r for r in rows if r["type"] == "no_answer"]
    n = len(rows) or 1
    return {
        "book_id": book_id,
        "n": len(rows),
        "recall@1": round(sum(r["recall@1"] for r in answered) / (len(answered) or 1), 3),
        "recall@3": round(sum(r["recall@3"] for r in answered) / (len(answered) or 1), 3),
        "cite_rate": round(sum(r["has_cite"] for r in answered) / (len(answered) or 1), 3),
        "hallucination_defense": round(
            sum(r["correct"] for r in noans) / (len(noans) or 1), 3),
        "accuracy": round(sum(r["correct"] for r in rows) / n, 3),
        "p50_ms": lat[len(lat) // 2] if lat else 0,
        "p95_ms": lat[max(int(len(lat) * 0.95) - 1, 0)] if lat else 0,
        "rows": rows,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--book", default="")
    ap.add_argument("--queries", default="")
    args = ap.parse_args()

    qs = DEFAULT_QUERIES
    if args.queries and Path(args.queries).exists():
        qs = json.loads(Path(args.queries).read_text(encoding="utf-8"))

    books = [args.book] if args.book else [b["book_id"] for b in
                                           store.bookshelf().get("books", [])]
    if not books:
        print("书架上没有书，先跑一次冷链路")
        return 1

    reports = [run(b, qs) for b in books]
    out_json = ROOT / "eval" / "report.json"
    out_json.write_text(json.dumps(reports, ensure_ascii=False, indent=2),
                        encoding="utf-8")

    lines = ["# 评测报告（证据链问答）", ""]
    for r in reports:
        lines += [
            f"## {r['book_id']}", "",
            f"- 题量：{r['n']}",
            f"- 检索命中率 Recall@1：**{r['recall@1']:.0%}**　Recall@3：**{r['recall@3']:.0%}**",
            f"- 带出处率：**{r['cite_rate']:.0%}**",
            f"- 幻觉防御率（无证据题不编造）：**{r['hallucination_defense']:.0%}**",
            f"- 综合正确率：**{r['accuracy']:.0%}**",
            f"- 延迟 P50：**{r['p50_ms']}ms**　P95：**{r['p95_ms']}ms**",
            "", "| 问题 | 出处 | 用时 | 判定 |", "|---|---|---|---|",
        ]
        for row in r["rows"]:
            pg = "、".join(f"第{p}页" for p in row["pages"]) or "—"
            lines.append(f"| {row['q']} | {pg} | {row['ms']}ms | "
                         f"{'✅' if row['correct'] else '❌'} |")
        lines.append("")
    (ROOT / "eval" / "report.md").write_text("\n".join(lines), encoding="utf-8")

    for r in reports:
        print(f"{r['book_id']}: R@1={r['recall@1']} R@3={r['recall@3']} "
              f"cite={r['cite_rate']} defense={r['hallucination_defense']} "
              f"p50={r['p50_ms']}ms p95={r['p95_ms']}ms")
    print(f"\n报告已生成：{ROOT/'eval'/'report.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
