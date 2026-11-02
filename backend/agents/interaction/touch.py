"""触控万物识别 Agent（创新点④）：
主路：视觉检测服务（SAM 分割 + 开放词汇检测）给全页候选区域，
点击坐标 -> 命中最优区域 -> 开放词汇命名；
兜底：检测服务不可用时裁 crop 交给 VLM 问答。
坐标约定：前端传归一化 (x, y)。"""

from pathlib import Path
from typing import Optional

import requests

from backend import config
from backend.agents.base import LLMClient, _parse_json_block
from backend.schemas import TouchResult, Region


def identify(book_id: str, page_no: int, image_path: str,
             x: float, y: float, time_s: Optional[float] = None) -> TouchResult:
    regions = _detect_regions(image_path)
    hit = _match_point(regions, x, y)
    if hit is not None:
        return TouchResult(
            page_no=page_no, region=Region(bbox=hit["bbox"],
                                           region_type=hit.get("type", "object"),
                                           name=hit.get("name", ""),
                                           confidence=hit.get("confidence", 0.0)),
            name=hit.get("name", ""), confidence=hit.get("confidence", 0.0),
            explanation=_explain(hit.get("name", ""), book_id, page_no),
            source="detection",
        )
    # 兜底：VLM 看点周围 crop
    return _vlm_fallback(image_path, x, y, page_no)


# ---------- 主路：检测服务 ----------
def _detect_regions(image_path: str):
    """GET {DETECTION_URL}/detect?image=... -> [{bbox, type, name, confidence}]
    bbox 归一化 [x, y, w, h]。服务未配置/不可达返回空。"""
    if not config.detection_url or config.detection_url == "xxxx":
        return []
    try:
        resp = requests.get(f"{config.detection_url.rstrip('/')}/detect",
                            params={"image": image_path}, timeout=15)
        return resp.json().get("regions", [])
    except Exception:
        return []


def _match_point(regions, x, y):
    """命中规则：包含该点的区域里选面积最小的（避免大框吞小对象）。"""
    inside = [r for r in regions
              if r["bbox"][0] <= x <= r["bbox"][0] + r["bbox"][2]
              and r["bbox"][1] <= y <= r["bbox"][1] + r["bbox"][3]]
    if not inside:
        return None
    return min(inside, key=lambda r: r["bbox"][2] * r["bbox"][3])


# ---------- 兜底：VLM crop 问答 ----------
def _vlm_fallback(image_path, x, y, page_no) -> TouchResult:
    from backend.services.vlm_client import ImageObjectAnalyzer
    analyzer = ImageObjectAnalyzer(config.image_analysis_url,
                                   config.image_api_key,
                                   config.image_model)
    prompt = (f"这是绘本画面，归一化坐标 ({x:.2f}, {y:.2f}) 处被小朋友点到了。"
              "请说出被点到的对象名称，并用一句适合幼儿的话介绍它。"
              '只输出 JSON：{"name": "...", "intro": "..."}')
    raw = analyzer._call_non_stream({"image_path": image_path, "prompt": prompt,
                                      "stream": False})
    name, intro = "画里的一个小角落", ""
    try:
        data = _parse_json_block(raw)
        name, intro = data.get("name", name), data.get("intro", "")
    except Exception:
        pass
    return TouchResult(page_no=page_no, name=name, confidence=0.5,
                       explanation=intro or _explain(name, "", page_no),
                       source="vlm_fallback")


# ---------- 讲解 ----------
def _explain(name: str, book_id: str, page_no: int) -> str:
    """优先从角色卡/百科取材，输出过安全审核的儿童向讲解。"""
    from backend.agents.safety.guard import ContentGuard
    source_hint = ""
    if book_id:
        from backend.agents.understanding import character_card
        for card in character_card.load_cards(book_id):
            if card.name == name:
                source_hint = f"，它是绘本里的主角，特点是{card.identity_tokens}"
                break
    guard = ContentGuard()
    text = f"{name}是一个可爱的绘本元素{source_hint}，你还想了解它什么呢？"
    g = guard.check(text)
    return text if g.passed else "这个我们先看看别的好不好？"
