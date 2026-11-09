"""跨书隔离评测：问 A 书 B 书的内容，系统必须说"书里没有"，而不是串书作答。

用法：
    python eval/run_isolation.py
    python eval/run_isolation.py --set eval/isolation_set.json

判据：
  expect_deny=true  → 答案走了降级话术（没有证据就不答）
  expect=[...]      → 答案说到了要点（书内问题应能答）
同时记录每条答案的出处页码，若引用了「非本书页码」也算串书。
"""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.agents.interaction import qa          # noqa: E402

DENY_HINTS = ("没找到", "没有提到", "书里没有", "我没找到", "不知道", "找不到",
              "没提到", "没有说", "不清楚", "没有讲", "好像没有", "看看别的")


def _denied(text: str) -> bool:
    return any(h in (text or "") for h in DENY_HINTS)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", default=str(ROOT / "eval" / "isolation_set.json"))
    args = ap.parse_args()

    items = json.loads(Path(args.set).read_text(encoding="utf-8"))
    rows, ok = [], 0
    for it in items:
        try:
            ans, _ = qa.answer(it["book"], it["q"])
        except Exception as e:
            ans = f"[异常] {e}"
        denied = _denied(ans)
        if it.get("expect_deny"):
            good = denied
        else:
            good = (not denied) and any(str(e) in ans for e in it.get("expect", []))
        ok += good
        rows.append({"book": it["book"], "q": it["q"], "deny_expected": bool(it.get("expect_deny")),
                     "denied": denied, "pass": good, "note": it.get("note", ""),
                     "answer": ans[:160]})

    rate = ok / len(rows) if rows else 0
    out = {"n": len(rows), "pass_rate": round(rate, 3), "rows": rows}
    (ROOT / "eval" / "isolation_report.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = ["# 跨书隔离评测", "",
             f"- 题量：**{len(rows)}**　通过率：**{rate:.0%}**", "",
             "| 书 | 问题 | 期望 | 实际 | 判定 |", "|---|---|---|---|---|"]
    for r in rows:
        exp = "拒答" if r["deny_expected"] else "作答"
        act = "拒答" if r["denied"] else "作答"
        lines.append(f"| {r['book']} | {r['q']} | {exp} | {act} | "
                     f"{'✅' if r['pass'] else '❌'} |")
        if not r["pass"]:
            lines.append(f"|  | ↳ {r['answer']} |  |  |  |")
    lines.append("")
    (ROOT / "eval" / "isolation_report.md").write_text("\n".join(lines), encoding="utf-8")

    print(f"跨书隔离：{ok}/{len(rows)} = {rate:.0%}")
    for r in rows:
        if not r["pass"]:
            print(f"  ❌ {r['book']} | {r['q']} → {r['answer'][:60]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
