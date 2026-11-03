"""分镜 Agent：把"一页绘本"翻译成动画脚本（创新点③⑥的前置）。
输出结构：事件、镜头运动、角色台词（打角色标签）、旁白、<SFX> 音效位、情绪。"""

from typing import Dict, List

from backend.agents.base import LLMClient
from backend.schemas import PageData, CharacterCard, StoryBible

_SHOT_SYSTEM = (
    "你是绘本动画分镜师。给你一页绘本的结构化内容和故事圣经，"
    "输出一页动画分镜 JSON。台词要口语化、适合幼儿；"
    "音效用 <SFX>标签</SFX> 形式内嵌在旁白/台词文本中。"
    "【时长硬约束】一页画面只有 5 秒，旁白必须控制在 40~50 字（约 12 秒读完），"
    "只能写本页最核心的一句话情节，禁止复述整页原文、禁止写总结性套话。"
    "【旁白与台词分工】旁白负责讲画面里发生的事；台词只写角色真正开口说的话"
    "（呼唤、对话、感叹、回答），严禁把旁白原句改写成台词——同一句话说两遍"
    "会让孩子以为读错了。一页台词 0~2 句，每句不超过 15 字。"
    "【音效】<SFX> 只放在句子与句子之间（或句末），不要插在一句话中间打断朗读；"
    "一页最多 1 个音效。"
)

SHOT_SCHEMA = """{
  "event": "本页动画推进的事件",
  "narration": "旁白文本，40~50 字（音效放在句末：<SFX>风声</SFX>）",
  "lines": [{"role": "角色名或narrator", "text": "角色开口说的话，每句不超过 15 字，不得复述旁白", "emotion": "happy|sad|gentle|excited"}],
  "camera": "推|拉|摇|移|静",
  "duration_s": 6,
  "recycles": ["回收的伏笔fid，可为空"]
}"""


def make_shot(page: PageData, bible: StoryBible,
              cards: List[CharacterCard] | None = None) -> Dict:
    from backend.agents.understanding.storybook import _get_agent as _bible_get_agent
    context = _bible_get_agent().context_for_generation(bible, page.page_no)
    card_hint = "、".join(c.name for c in (cards or [])) or "（未识别到角色）"
    age_fit = (getattr(page, "age_fit", "") or "3-6").strip()

    llm = LLMClient(system_prompt=_SHOT_SYSTEM)
    shot = llm.call_json(
        f"{context}\n\n"
        f"第 {page.page_no} 页原始内容：\n文字：{page.ocr_text}\n"
        f"画面：{page.vlm_description}\n出场角色：{page.characters}（角色库：{card_hint}）\n"
        f"适读年龄：{age_fit}。{_age_hint(age_fit)}\n\n"
        f"只输出 JSON：\n{SHOT_SCHEMA}",
        max_new_token=640,
    )
    if not shot:
        # 降级：直接用原文当旁白，保底可生成
        shot = {
            "event": page.narrative_event or page.vlm_description,
            "narration": page.ocr_text or page.vlm_description,
            "lines": [], "camera": "静", "duration_s": 6, "recycles": [],
        }
    shot.setdefault("page_no", page.page_no)
    shot["narration"] = _fit_narration(shot.get("narration", ""), page)
    shot["lines"] = _fit_lines(shot.get("lines", []))
    return shot


# ---- 时长守卫：旁白过长会让 5 秒画面循环五六遍，这里硬压到可读范围 ----
_MAX_NARRATION = 45          # 目标上限（字，约 12~15 秒读完）
_HARD_NARRATION = 110        # 超过此长度无条件截断


def _fit_narration(text: str, page) -> str:
    """把旁白压到 ~45 字：先按句截断，超长再请 LLM  condense 一次。"""
    text = (text or "").strip()
    if _zh_len(text) <= _MAX_NARRATION:
        return text
    # 1) 先按句截到刚好够长
    clipped, total = [], 0
    for sent in _split_sent(text):
        if total and total + _zh_len(sent) > _MAX_NARRATION:
            break
        clipped.append(sent)
        total += _zh_len(sent)
    if clipped:
        return "".join(clipped)
    # 2) 单句就超长：请模型压一句
    try:
        llm = LLMClient(system_prompt="你是儿童绘本编辑，只做压缩，不新增内容。")
        short = llm.chat(f"把下面这句旁白压缩到 {_MAX_NARRATION} 字以内，保留原有 <SFX> 标签，"
                         f"只输出压缩后的文本：\n{text}", max_new_token=160)
        short = (short or "").strip().split("\n")[0]
        if short and _zh_len(short) <= _HARD_NARRATION:
            return short
    except Exception:
        pass
    return text[:_HARD_NARRATION]


def _fit_lines(lines) -> list:
    """台词每句不超过 15 字，且最多保留 3 句，避免一页念太久。"""
    out = []
    for l in (lines or [])[:2]:
        if not isinstance(l, dict):
            continue
        t = (l.get("text") or "").strip()
        if _zh_len(t) > 18:
            t = t[:18]
        if t:
            l["text"] = t
            out.append(l)
    return out


def _split_sent(text: str):
    import re
    return [s for s in re.split(r"(?<=[。！？；!?])", text) if s]


def _zh_len(s: str) -> int:
    """中文按 1 字算，连续英文/数字串按整体 1 个词算。"""
    import re
    return len(re.findall(r"[\u4e00-\u9fff]|[A-Za-z0-9]+", s or ""))


def _age_hint(age_fit: str) -> str:
    """按适读年龄给出语言难度约束（创新点⑨的年龄适配落到生成侧）。

    视觉模型会给出每页的适读区间，低龄页要求句子更短、用词更具体，
    高龄页允许出现简单因果与情绪词。
    """
    import re
    nums = [int(n) for n in re.findall(r"\d+", age_fit or "")][:2]
    hi = max(nums) if nums else 6
    if hi <= 4:
        return ("这个年龄的孩子只能听懂很短的句子：每句不超过 8 个字，"
                "只用看得见摸得着的具体事物，不要出现抽象情绪词和因果连接词。")
    if hi <= 6:
        return ("每句不超过 12 个字，多用具体名词和动作，"
                "可以出现开心、害怕这类简单情绪词，不要讲道理。")
    if hi <= 9:
        return "可以用 15 字左右的句子，允许简单的因果（因为…所以…）和心理描写。"
    return "句子可以稍长，允许少量抒情与总结。"
