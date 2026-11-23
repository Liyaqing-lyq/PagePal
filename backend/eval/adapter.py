"""统一评测接口适配层。
命题组定稿的输出格式/评测接口落地前，先按赛题规则的评分维度把自评数据
组织好（正确率 / 检索准确率 / 延迟 / 触控识别率），定稿后只需改 _format 一处。"""

import json
import time
from pathlib import Path
from typing import Dict, List

from backend import config


def run_query_set(book_id: str, queries: List[Dict]) -> Dict:
    """queries: [{"query_id":..., "audio":..., "text":..., "expected_page":...}]
    逐条跑热链路问答，统计正确率/检索命中/延迟分布，产出评测 JSON。"""
    from backend.agents.interaction import query_nlu, qa

    results, hits, latency = [], 0, []
    for q in queries:
        t0 = time.time()
        raw = q.get("text", "")
        nlu = query_nlu.understand(raw)
        # 语言以原始提问为准，中文问中文答、英文问英文答
        text, evidences = qa.answer(book_id, nlu["query"], lang=qa.lang_of(raw))
        cost = time.time() - t0
        latency.append(cost)
        page_hit = bool(evidences and q.get("expected_page") in
                        [e.page_no for e in evidences])
        hits += page_hit
        results.append({
            "query_id": q.get("query_id"),
            "intent": nlu["intent"], "answer": text,
            "evidence_pages": [e.page_no for e in evidences],
            "expected_page": q.get("expected_page"),
            "hit": page_hit, "latency_s": round(cost, 3),
        })
    n = max(len(queries), 1)
    report = {
        "book_id": book_id,
        "accuracy_page_hit": round(hits / n, 4),
        "latency_p50_s": round(sorted(latency)[len(latency) // 2], 3) if latency else None,
        "latency_avg_s": round(sum(latency) / n, 3),
        "budget_e2e_s": config.latency_budget["e2e_first_voice"],
        "results": results,
    }
    out = config.OUTPUT_DIR / book_id / "eval_report.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report
