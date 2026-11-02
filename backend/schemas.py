"""四个核心数据契约：页面 JSON、角色资产卡、故事圣经、视频索引。
全链路模块只认这四张契约，跨模块协作以 schema 为准。"""

from typing import List, Optional, Dict, Any
from pydantic import BaseModel, Field


class Region(BaseModel):
    """页面/帧上的一个区域（bbox 为 [x, y, w, h]，相对坐标 0-1）"""
    bbox: List[float]
    region_type: str = Field(description="character | object | scene | text")
    name: Optional[str] = None
    confidence: Optional[float] = None


# ---------- 契约一：页面 JSON（内容理解层产出） ----------

class PageData(BaseModel):
    book_id: str
    page_no: int
    image_path: str
    ocr_text: str = ""
    ocr_blocks: List[Dict[str, Any]] = []       # [{"text":..., "bbox":...}]
    image_regions: List[Region] = []
    vlm_description: str = ""
    characters: List[str] = []                   # 本页出场角色名
    scene: str = ""
    narrative_event: str = ""
    emotion: str = ""
    age_fit: str = "3-6"


# ---------- 契约二：角色资产卡（风格一致性约束源） ----------

class CharacterCard(BaseModel):
    book_id: str
    character_id: str
    name: str
    ref_images: List[str] = []                   # 跨页裁出的参考图路径
    color_palette: List[str] = []                # ["#F5C4B3", ...]
    style_prompt: str = ""                       # 画风约束，注入每次文生图
    identity_tokens: str = ""                    # 外观特征 token
    voice_id: Optional[str] = None               # 配音音色
    first_seen_page: Optional[int] = None


# ---------- 契约三：故事圣经（页间连贯状态源） ----------

class Foreshadow(BaseModel):
    fid: str
    set_on_page: int
    resolved_on_page: Optional[int] = None
    content: str = ""


class BiblePageState(BaseModel):
    page_no: int
    event: str = ""
    mood: str = ""


class StoryBible(BaseModel):
    book_id: str
    title: str = ""
    premise: str = ""
    timeline: List[BiblePageState] = []
    character_states: Dict[str, Dict[str, Any]] = {}
    foreshadows: List[Foreshadow] = []

    def unresolved(self) -> List[Foreshadow]:
        return [f for f in self.foreshadows if f.resolved_on_page is None]


# ---------- 契约四：视频索引条目（证据检索的载体） ----------

class VideoSegment(BaseModel):
    book_id: str
    video_id: str
    segment_id: str
    t_start: float
    t_end: float
    page_no: int
    caption: str = ""                # 分镜/字幕文本
    vlm_scene: str = ""              # 画面内容描述
    asr_transcript: str = ""         # 配音转写
    roles: List[str] = []


# ---------- 交互侧 ----------

class Evidence(BaseModel):
    segment: VideoSegment
    score: float
    source: str = Field(description="vector | bm25 | fused")


class QARecord(BaseModel):
    """多模态对话历史条目：语音、图片以引用路径留存"""
    session_id: str
    role: str                                     # user | assistant
    text: str = ""
    audio_path: Optional[str] = None
    image_path: Optional[str] = None
    evidences: List[str] = []                     # segment_id 列表
    age_fit: str = "3-6"
    ts: float = 0


class TouchResult(BaseModel):
    segment_id: Optional[str] = None
    page_no: Optional[int] = None
    region: Optional[Region] = None
    name: str = ""
    confidence: float = 0.0
    explanation: str = ""
    source: str = Field(description="detection | vlm_fallback")


class GuardResult(BaseModel):
    passed: bool
    level: str = "pass"                           # pass | warn | block
    hits: List[str] = []
    age_fit: str = "3-6"
    reviewer: str = "wordlist+llm"
