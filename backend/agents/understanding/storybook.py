"""故事圣经 Agent：维护时间线、角色状态、未回收伏笔（创新点③页间连贯）。
生成第 N 页分镜前注入当前圣经状态，强制推进或回收时间线。"""

import json
from pathlib import Path
from typing import List, Optional

from backend import config
from backend.agents.base import LLMClient
from backend.schemas import StoryBible, PageData, BiblePageState, Foreshadow

_BIBLE_SYSTEM = (
    "你是绘本叙事监督。你的职责是维护一本绘本的“故事圣经”："
    "时间线、角色状态、伏笔。输出必须是严格的 JSON。"
)

UPDATE_SCHEMA = """{
  "timeline": [{"page_no": 页码, "event": "本页事件", "mood": "情绪"}],
  "character_states": {"角色名": {"mood": "当前情绪", "knows": ["已知信息"], "wants": "当前愿望"}},
  "new_foreshadows": [{"fid": "f3", "set_on_page": 页码, "content": "伏笔内容"}],
  "resolved": ["被本页回收的 fid 列表"]
}"""


class StoryBibleAgent:
    def __init__(self):
        self.llm = LLMClient(system_prompt=_BIBLE_SYSTEM)

    @staticmethod
    def _title_from(text: str) -> str:
        """从首页文字里取书名：优先整句，超长在标点处断，别切出半个词。"""
        import re as _re
        t = " ".join((text or "").split())
        if not t:
            return "绘本"
        m = _re.match(r"^(.{2,20}?)[。！？!?…]", t)
        if m and len(m.group(1)) >= 4:
            return m.group(1)
        if len(t) <= 12:
            return t
        if len(t) <= 20 and t[-1] in "。！？…":
            return t
        cut = t[:20]
        for sep in ("，", "、", "；", "：", " "):
            i = cut.rfind(sep)
            if i >= 6:
                return cut[:i]
        return cut[:18] + "…" if len(t) > 20 else cut

    def build_and_save(self, pages: List[PageData]) -> StoryBible:
        title = self._title_from(pages[0].ocr_text)
        if title == "绘本" and getattr(pages[0], "narrative_event", ""):
            # 无字绘本：没有正文可取名，退回用第一页的画面事件命名
            title = self._title_from(pages[0].narrative_event)
        bible = StoryBible(book_id=pages[0].book_id, title=title)
        for page in pages:
            self.update(bible, page)
        self._save(bible)
        return bible

    def update(self, bible: StoryBible, page: PageData):
        """读入一页，滚动更新圣经（对应流水线里的逐页 tick）。"""
        current = json.dumps({
            "timeline": [t.model_dump() for t in bible.timeline[-5:]],
            "character_states": bible.character_states,
            "foreshadows": [f.model_dump() for f in bible.foreshadows],
        }, ensure_ascii=False)
        result = self.llm.call_json(
            f"已有圣经状态：\n{current}\n\n"
            f"第 {page.page_no} 页内容：\n文字：{page.ocr_text}\n"
            f"画面：{page.vlm_description}\n事件：{page.narrative_event}\n\n"
            f"请更新圣经。只输出 JSON：\n{UPDATE_SCHEMA}",
            max_new_token=768,
        )
        if not result:
            # 模型不可用时的保守策略：只记录事件，不动状态
            bible.timeline.append(BiblePageState(page_no=page.page_no, event=page.narrative_event))
            return
        for t in result.get("timeline", []):
            if t.get("page_no") == page.page_no:
                bible.timeline = [x for x in bible.timeline if x.page_no != page.page_no]
                bible.timeline.append(BiblePageState(**t))
        bible.character_states.update(result.get("character_states", {}))
        known_fids = {f.fid for f in bible.foreshadows}
        for f in result.get("new_foreshadows", []):
            if f.get("fid") not in known_fids:
                bible.foreshadows.append(Foreshadow(**f))
        for fid in result.get("resolved", []):
            for f in bible.foreshadows:
                if f.fid == fid:
                    f.resolved_on_page = page.page_no

    # ---- 生成分镜时注入的上下文 ----
    def context_for_generation(self, bible: StoryBible, page_no: int) -> str:
        unresolved = "\n".join(f"- {f.fid}: {f.content}（第{f.set_on_page}页埋下）"
                              for f in bible.unresolved())
        recent = "\n".join(f"- 第{t.page_no}页：{t.event}" for t in bible.timeline[-3:])
        states = "\n".join(f"- {k}: {v.get('mood', '')} 想要{v.get('wants', '')}"
                           for k, v in bible.character_states.items())
        return (f"【时间线】\n{recent or '（本页是开篇）'}\n"
                f"【角色状态】\n{states or '（暂无）'}\n"
                f"【未回收伏笔】\n{unresolved or '（暂无）'}\n"
                f"现在请为第 {page_no} 页生成分镜：事件要么推进时间线，要么回收某个伏笔，"
                f"禁止与已有时间线矛盾。")

    def tick(self, bible: StoryBible, page: PageData, shot: dict):
        """分镜生成后按分镜实际内容更新圣经（分镜可能回收伏笔）。"""
        page.narrative_event = shot.get("event", page.narrative_event)
        self.update(bible, page)

    def _save(self, bible: StoryBible):
        path = self._path(bible.book_id)
        path.write_text(bible.model_dump_json(indent=2), encoding="utf-8")

    def _path(self, book_id: str) -> Path:
        d = config.OUTPUT_DIR / book_id
        d.mkdir(parents=True, exist_ok=True)
        return d / "bible.json"


def load(book_id: str) -> Optional[StoryBible]:
    path = config.OUTPUT_DIR / book_id / "bible.json"
    if not path.exists():
        return None
    return StoryBible(**json.loads(path.read_text(encoding="utf-8")))


# 模块级单例，pipeline / 交互侧共用
_instance = StoryBibleAgent()


# ---------- 模块级单例包装：流水线按模块函数调用 ----------

_agent = None


def _get_agent() -> "StoryBibleAgent":
    global _agent
    if _agent is None:
        _agent = StoryBibleAgent()
    return _agent


def build_and_save(pages):
    return _get_agent().build_and_save(pages)


def tick(bible, page, shot):
    _get_agent().tick(bible, page, shot)
