"""引导式伴读 Agent（创新点⑧）：
页末基于"未回收伏笔"生成开放式提问；孩子回答后给鼓励式反馈（不判对错）；
全书读完生成 3-5 题读后小测 + 星星反馈。"""

from typing import Dict, List, Optional

from backend import config
from backend.agents.base import LLMClient
from backend.schemas import StoryBible, PageData

_GUIDE_SYSTEM = (
    "你是幼儿阅读引导老师。你的提问是开放式的、没有标准答案，"
    "目的是让孩子表达和思考。语言口语化，一次只问一个问题，不超过 30 字。"
)


def page_hook(bible: Optional[StoryBible], page: PageData) -> Dict:
    """页末钩子：返回 {question, options}，options 用于前端按钮（也可语音自由回答）。"""
    llm = LLMClient(system_prompt=_GUIDE_SYSTEM, model=config.llm_lite_model)
    unresolved = ""
    if bible:
        unf = bible.unresolved()
        if unf:
            unresolved = f"可以围绕这个伏笔提问：{unf[0].content}"
    result = llm.call_json(
        f"第{page.page_no}页内容：{page.vlm_description} {page.ocr_text}\n{unresolved}\n"
        '请生成一个开放式提问。只输出 JSON：{"question": "...", "options": ["...", "...", "..."]}',
        max_new_token=200,
    )
    if not result:
        return {"question": f"小朋友，你觉得{page.characters[0] if page.characters else '小主角'}"
                            f"接下来会怎么做呢？", "options": []}
    return {"question": result.get("question", ""),
            "options": result.get("options", [])[:3]}


def encourage(question: str, child_answer: str) -> str:
    """鼓励式反馈：只正向引导，不纠错。"""
    llm = LLMClient(system_prompt=_GUIDE_SYSTEM, model=config.llm_lite_model)
    text, ok = llm.call(
        f"孩子被问到“{question}”，回答是“{child_answer}”。"
        "请给一句温暖具体的鼓励（夸孩子思考的角度），40字内，不要评判对错。",
        max_new_token=100)
    if not ok:
        return "你的想法真棒！我们继续看下去～"
    return text


def quiz(bible: Optional[StoryBible], pages: List[PageData], n: int = 4) -> List[Dict]:
    """读后小测：全书完出 n 道趣味题。"""
    summary = "\n".join(f"第{p.page_no}页：{p.ocr_text or p.vlm_description}" for p in pages)
    llm = LLMClient(model=config.llm_lite_model)
    result = llm.call_json(
        f"绘本内容：\n{summary}\n\n请出 {n} 道 3-6 岁趣味理解题（单选，四个选项）。"
        '只输出 JSON：[{{"q": "...", "options": ["A...","B...","C...","D..."], "answer": 0}}]',
        max_new_token=800,
    )
    if not isinstance(result, list):
        return []
    return [q for q in result if isinstance(q, dict) and q.get("q")][:n]
