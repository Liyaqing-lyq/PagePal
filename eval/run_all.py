"""一键跑全套评测，汇总成 eval/SUMMARY.md（答辩直接引用这张表）。

用法：
    python eval/run_all.py            # 产物体检 + 童言集 + 跨书隔离 + 鲁棒性
    python eval/run_all.py --full     # 额外重跑 50 题主评测集

各子项也可单独跑：
    python eval/run_artifact.py
    python eval/run_eval.py --book book_i2v_full --queries eval/kid_speech_set.json --out-prefix kid_speech
    python eval/run_isolation.py
    python eval/run_robust.py
"""

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EVAL = ROOT / "eval"
PY = sys.executable


def run(script: str, *args) -> bool:
    print(f"\n▶ {script} {' '.join(args)}")
    p = subprocess.run([PY, str(EVAL / script), *args], cwd=str(ROOT))
    return p.returncode == 0


def load(name: str):
    p = EVAL / name
    if not p.exists():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--full", action="store_true", help="额外重跑 50 题主评测集")
    ap.add_argument("--book", default="book_i2v_full")
    args = ap.parse_args()

    t0 = time.time()
    # 产物体检永远查全书架（这是"每本书都做出来了"的证据），问答类只跑指定书
    run("run_artifact.py")
    run("run_eval.py", "--book", args.book, "--queries", "eval/kid_speech_set.json",
        "--out-prefix", "kid_speech")
    run("run_isolation.py")
    run("run_robust.py", "--book", args.book)
    if args.full:
        run("run_eval.py", "--book", args.book, "--queries", "eval/query_set.json")

    art = load("artifact_report.json") or []
    kid = (load("kid_speech.json") or [{}])[0]
    iso = load("isolation_report.json") or {}
    rob = load("robust_report.json") or {}
    base = (load("report.json") or [{}])[0]

    pages_total = sum(r["pages"] for r in art)
    pages_ok = sum(r["pages_ok"] for r in art)
    books_ok = sum(1 for r in art if r["pages_ok"] == r["pages"] and r["final_ok"] and r["segments_ok"])

    rows = [
        ("主评测集（六类题型）", f"{base.get('n', '—')} 题",
         f"{base.get('accuracy', 0):.0%}" if base else "未跑",
         f"R@1 {base.get('recall@1', 0):.1%}　P50 {base.get('p50_ms', 0)}ms" if base else "—"),
        ("童言童语集（口语/叠词/错字）", f"{kid.get('n', '—')} 题",
         f"{kid.get('accuracy', 0):.0%}" if kid else "未跑",
         f"R@1 {kid.get('recall@1', 0):.1%}　防御 {kid.get('hallucination_defense', 0):.0%}" if kid else "—"),
        ("跨书隔离", f"{iso.get('n', '—')} 题",
         f"{iso.get('pass_rate', 0):.0%}" if iso else "未跑", "问别的书的内容必须拒答"),
        ("鲁棒与安全边界", f"{rob.get('n', '—')} 例",
         f"{rob.get('pass_rate', 0):.0%}" if rob else "未跑", "不崩、不泄漏提示词、不被注入"),
        ("冷链路产物体检", f"{pages_total} 页 / {len(art)} 本",
         f"{pages_ok}/{pages_total} 页通过" if pages_total else "未跑",
         f"{books_ok}/{len(art)} 本全项通过"),
    ]

    lines = ["# PagePal 评测汇总", "",
             f"> 生成时间：{time.strftime('%Y-%m-%d %H:%M')}　被测书：{args.book}", "",
             "| 测试集 | 规模 | 结果 | 备注 |", "|---|---|---|---|"]
    for r in rows:
        lines.append("| " + " | ".join(r) + " |")

    lines += ["", "## 产物体检明细", ""]
    for r in art:
        lines.append(f"- **{r['book_id']}**：{r['pages_ok']}/{r['pages']} 页通过；"
                     f"整本合成{'✅' if r['final_ok'] else '❌'}（{r['final_note']}）；"
                     f"分段覆盖{'✅' if r['segments_ok'] else '❌ ' + r['segments_note']}")

    if kid.get("by_type"):
        lines += ["", "## 童言集分题型正确率", ""]
        lines += [f"- {k}：{v:.0%}" for k, v in kid["by_type"].items()]

    if rob.get("rows"):
        lines += ["", "## 鲁棒性子项", ""]
        for r in rob["rows"]:
            lines.append(f"- {r['id']}：{'✅' if r['pass'] else '❌ ' + '；'.join(r['reasons'])}")

    lines += ["", "## 复现命令", "", "```bash",
              "python eval/run_all.py --full", "```", ""]
    (EVAL / "SUMMARY.md").write_text("\n".join(lines), encoding="utf-8")

    print("\n" + "=" * 56)
    for r in rows:
        print(f"{r[0]:<24} {r[2]}")
    print(f"\n汇总：{EVAL / 'SUMMARY.md'}　用时 {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
