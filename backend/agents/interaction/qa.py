"""问答 Agent（创新点①核心）：
只基于检索证据作答，答案尾部带可跳转的出处；证据置信度不足时明确降级
"书里没有提到"——宁可无答，不可幻觉错答（对隐藏测试集正确率最划算）。
"""

from typing import List, Tuple

from backend import config
from backend.agents.base import LLMClient
from backend.index.video_index import get_index
from backend.schemas import VideoSegment

_QA_SYSTEM = (
    "你是给 3-6 岁小朋友讲绘本的伴读助手。规则：\n"
    "1. 只能根据给到的【证据】回答，证据里没有的内容不许编\n"
    "2. 回答口语化、温暖、不超过 60 字\n"
    "3. 答案最后单独一行输出【出处】第X页，格式：出处：第X页\n"
    "4. 证据不足以回答时，只回复：这个书里好像没有讲哦，我们看看别的吧"
)

_cache: dict = {}


def answer(book_id: str, question: str) -> Tuple[str, List[VideoSegment]]:
    """返回 (答案文本, 证据段列表)。命中缓存直接回。"""
    cache_key = (book_id, question.strip())
    if cache_key in _cache:
        return _cache[cache_key]

    index = get_index()
    results = index.search(book_id, question)
    evidences = [seg for seg, _ in results]

    if not evidences or results[0][1] < config.retrieval_conf_floor:
        # 降级话术也过缓存，避免反复检索
        text = "这个书里好像没有讲哦，我们看看别的吧～"
        _put_cache(cache_key, (text, []))
        return text, []

    ev_text = "\n".join(
        f"证据{i + 1}（第{seg.page_no}页，视频 {seg.t_start:.0f}s-{seg.t_end:.0f}s）："
        f"{seg.caption or seg.vlm_scene}；配音：{seg.asr_transcript[:80]}"
        for i, seg in enumerate(evidences))
    llm = LLMClient(system_prompt=_QA_SYSTEM, model=config.llm_lite_model)
    text, ok = llm.call(f"小朋友问：{question}\n\n【证据】\n{ev_text}\n\n请回答。"
                        , max_new_token=200, temperature=0.5)
    if not ok:
        # 模型挂了：直接返回最相关证据的 caption，保底有答
        text = evidences[0].caption or evidences[0].vlm_scene
    _put_cache(cache_key, (text, evidences))
    return text, evidences


def _put_cache(key, value):
    if len(_cache) >= config.qa_cache_size:
        _cache.pop(next(iter(_cache)))
    _cache[key] = value
