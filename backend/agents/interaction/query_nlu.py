"""Query 理解 Agent：儿童口语 -> 检索友好的 query + 意图分流。
"那个圆滚滚的是谁呀" -> 检索前补全成"圆滚滚的角色是谁"；同时判断意图走问答还是找画面。
轻量规则优先，规则兜不住才上小模型，控制首字延迟。"""

import re

from backend import config
from backend.agents.base import LLMClient

_FILLERS = re.compile(r"(呀|哦|呢|吧|啊|嗯+|诶+|哈+|嘻嘻|嘿嘿)+")
_INTENTS = {"find_scene": re.compile(r"(哪一页|第几页|在哪里|哪段|哪一段|跳到|放.*)")}


def understand(question: str) -> dict:
    """返回 {query, intent}。intent: qa | find_scene。"""
    q = _FILLERS.sub("", question).strip() or question
    intent = "qa"
    for name, pat in _INTENTS.items():
        if pat.search(q):
            intent = name
            break
    if len(q) >= 6:
        return {"query": q, "intent": intent}
    # 太短/太口语的 query 用小模型改写，检索召回才有戏
    llm = LLMClient(model=config.llm_lite_model)
    result = llm.call_json(
        f"小朋友问绘本时说：\"{question}\"。请改写成适合检索的完整问句，保持原意。"
        '只输出 JSON：{"query": "..."}', max_new_token=64)
    if result and result.get("query"):
        return {"query": result["query"], "intent": intent}
    return {"query": q, "intent": intent}
