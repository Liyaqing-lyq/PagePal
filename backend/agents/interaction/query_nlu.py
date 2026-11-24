"""Query 理解 Agent：儿童口语 -> 检索友好的 query + 意图分流。
"那个圆滚滚的是谁呀" -> 检索前补全成"圆滚滚的角色是谁"；同时判断意图走问答还是找画面。
轻量规则优先，规则兜不住才上小模型，控制首字延迟。"""

import re

from backend import config
from backend.agents.base import LLMClient

_FILLERS = re.compile(r"(呀|哦|呢|吧|啊|嗯+|诶+|哈+|嘻嘻|嘿嘿)+")
# 企业赛脚本里「找到…的画面」「找一找…」是最高频的找画面句式，
# 旧正则只认「哪一页/在哪里」，会把它们全判成普通问答，前端就不跳页了。
# 「放.*」太宽泛（「放轻松」也命中），收窄成明确的翻页说法。
_INTENTS = {
    "find_scene": re.compile(
        r"(哪一页|第几页|在哪里|哪段|哪一段|跳到|找到|找一找|找找|"
        r"找.*画面|哪里有|哪一页有|帮我找|翻到|放到第|放第|带我.*页|"
        r"\bfind\b|show me|which page|take me to|jump to|go to page|"
        r"page with|where is|where are|where's)",
        re.I),
}


def understand(question: str) -> dict:
    """返回 {query, intent}。intent: qa | find_scene。"""
    q = _FILLERS.sub("", question).strip() or question
    intent = "qa"
    for name, pat in _INTENTS.items():
        if pat.search(q):
            intent = name
            break
    # 短但已经是完整问句（「它叫什么？」「她想念谁？」）不必走小模型改写：
    # 改写既增加首字延迟、又要花上游额度，还会把演示脚本里登记好的固定问句
    # 换成另一种说法，导致离线标准答案匹配不上。只有口语碎片才需要补全。
    if len(q) >= 6 or q.endswith(("？", "?")):
        return {"query": q, "intent": intent}
    # 太短/太口语的 query 用小模型改写，检索召回才有戏
    llm = LLMClient(model=config.llm_lite_model)
    result = llm.call_json(
        f"小朋友问绘本时说：\"{question}\"。请改写成适合检索的完整问句，保持原意，"
        "且必须与提问使用同一种语言（中文提问输出中文，英文提问输出英文）。"
        '只输出 JSON：{"query": "..."}', max_new_token=64)
    if result and result.get("query"):
        return {"query": result["query"], "intent": intent}
    return {"query": q, "intent": intent}
