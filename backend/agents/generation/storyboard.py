"""分镜 Agent：把"一页绘本"翻译成动画脚本（创新点③⑥的前置）。
输出结构：事件、镜头运动、角色台词（打角色标签）、旁白、<SFX> 音效位、情绪。"""

from typing import Dict, List

from backend.agents.base import LLMClient
from backend.schemas import PageData, CharacterCard, StoryBible

_SHOT_SYSTEM = (
    "你是绘本动画分镜师。给你一页绘本的结构化内容和故事圣经，"
    "输出一页动画分镜 JSON。台词要口语化、适合幼儿；"
    "音效用 <SFX>标签</SFX> 形式内嵌在旁白/台词文本中。"
)

SHOT_SCHEMA = """{
  "event": "本页动画推进的事件",
  "narration": "旁白文本（可含 <SFX>风声</SFX>）",
  "lines": [{"role": "角色名或narrator", "text": "台词", "emotion": "happy|sad|gentle|excited"}],
  "camera": "推|拉|摇|移|静",
  "duration_s": 6,
  "recycles": ["回收的伏笔fid，可为空"]
}"""


def make_shot(page: PageData, bible: StoryBible,
              cards: List[CharacterCard] | None = None) -> Dict:
    from backend.agents.understanding.storybook import _get_agent as _bible_get_agent
    context = _bible_get_agent().context_for_generation(bible, page.page_no)
    card_hint = "、".join(c.name for c in (cards or [])) or "（未识别到角色）"

    llm = LLMClient(system_prompt=_SHOT_SYSTEM)
    shot = llm.call_json(
        f"{context}\n\n"
        f"第 {page.page_no} 页原始内容：\n文字：{page.ocr_text}\n"
        f"画面：{page.vlm_description}\n出场角色：{page.characters}（角色库：{card_hint}）\n\n"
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
    return shot
