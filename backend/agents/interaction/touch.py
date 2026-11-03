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
    context = _page_context(book_id, page_no)
    regions = _detect_regions(image_path, context)
    hit = _match_point(regions, x, y)
    if hit is not None and hit.get("name"):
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
    return _vlm_fallback(image_path, x, y, page_no, context=context)


# ---------- 主路：检测服务 ----------
# 同一张图的检测结果缓存，避免小朋友反复点同一页时重复调模型
_REGION_CACHE: dict = {}


def _page_context(book_id: str, page_no: int) -> str:
    """本页 OCR + 本书角色清单：局部裁剪没有语境，命名时要靠它。

    "棕色矩形"只有结合"小床变成月亮船"的正文和角色库才能叫对小床；
    给 VL 一份候选词表还能把跨页命名稳定下来（不然同一页一会儿叫
    月亮一会儿叫太阳）。
    """
    import json
    ctx = ""
    try:
        p = (Path(config.OUTPUT_DIR) / book_id / "structured"
             / f"page_{int(page_no):03d}.json")
        if p.exists():
            ctx = json.loads(p.read_text(encoding="utf-8")).get("ocr_text", "") or ""
    except Exception:
        pass
    try:
        from backend.agents.understanding.storybook import load as load_bible
        bible = load_bible(book_id)
        names = list((bible.character_states or {}).keys())
        if names:
            ctx += f" 本书里出现的角色和物品：{('、'.join(names))}。"
    except Exception:
        pass
    return ctx


def _detect_regions(image_path: str, context: str = ""):
    """三级检测：外部服务 -> 本地 OpenCV 提议+开放词汇命名 -> 空（交给 VLM 兜底）。
    bbox 归一化 [x, y, w, h]。"""
    try:
        key = (str(image_path), Path(image_path).stat().st_mtime)
    except Exception:
        key = (str(image_path), 0)
    if key in _REGION_CACHE:
        return _REGION_CACHE[key]

    regions = []
    # 1) 外部检测服务（比赛若提供 SAM/开放词汇服务则优先）
    if config.detection_url and config.detection_url != "xxxx":
        try:
            resp = requests.get(f"{config.detection_url.rstrip('/')}/detect",
                                params={"image": image_path}, timeout=15)
            regions = resp.json().get("regions", []) or []
        except Exception:
            regions = []
    # 2) 本地内置检测主路：区域提议 + 一次 VL 批量命名，零额外模型依赖
    if not regions:
        try:
            from backend.services.detector import detect
            regions = detect(image_path, context=context) or []
        except Exception as e:
            print(f"[touch] 本地检测失败: {e}")
            regions = []

    _REGION_CACHE[key] = regions
    return regions


def _match_point(regions, x, y):
    """命中规则：包含该点的区域里选面积最小的（避免大框吞小对象）。"""
    inside = [r for r in regions
              if r["bbox"][0] <= x <= r["bbox"][0] + r["bbox"][2]
              and r["bbox"][1] <= y <= r["bbox"][1] + r["bbox"][3]]
    if not inside:
        return None
    return min(inside, key=lambda r: r["bbox"][2] * r["bbox"][3])


# ---------- 兜底：VLM crop 问答 ----------
def _vlm_fallback(image_path, x, y, page_no, context: str = "") -> TouchResult:
    from backend.services.vlm_client import ImageObjectAnalyzer
    analyzer = ImageObjectAnalyzer(config.image_analysis_url,
                                   config.image_api_key,
                                   config.image_model)
    prompt = (f"这是一页绘本，归一化坐标 ({x:.2f}, {y:.2f}) 处（左上为原点）"
              "被小朋友点到了。请说出被点到的对象名称。"
              "点到天空/背景就叫「星空」，点到文字就叫「文字」；"
              "必须给出具体的名字，禁止回答「角落」「局部」「画面」这类模糊词。"
              f"{(context or '')[:150]} "
              '只输出 JSON：{"name": "...", "intro": "用一句适合幼儿的话介绍它"}')
    raw = analyzer._call_non_stream({"image_path": image_path, "prompt": prompt,
                                      "stream": False})
    name, intro = "画里的一个小角落", ""
    try:
        data = _parse_json_block(raw)
        name, intro = data.get("name", name), data.get("intro", "")
    except Exception:
        pass
    # 模糊回答再兜一次：按位置粗判背景/文字
    if name in ("画里的一个小角落", "局部", "画面") or not name:
        name = "文字" if y > 0.78 else "星空"
    return TouchResult(page_no=page_no, name=name, confidence=0.5,
                       explanation=intro or _explain(name, "", page_no),
                       source="vlm_fallback")


# ---------- 讲解 ----------
_EXPLAIN_CACHE: dict = {}


def _explain(name: str, book_id: str, page_no: int) -> str:
    """一句话幼儿向讲解：先查角色卡取材，再用轻量模型润色，最后过安全审核。"""
    key = (name, book_id, page_no)
    if key in _EXPLAIN_CACHE:
        return _EXPLAIN_CACHE[key]

    source_hint = ""
    if book_id:
        try:
            from backend.agents.understanding import character_card
            for card in character_card.load_cards(book_id):
                if card.name == name:
                    source_hint = f"，它是这本书里的角色，特点是{card.identity_tokens}"
                    break
        except Exception:
            pass

    text = ""
    try:
        llm = LLMClient(system_prompt="你是给 3-6 岁孩子讲绘本的温柔老师，"
                                      "只用一句话，口语化、有画面感，不超过 40 字。",
                        model=config.llm_lite_model)
        got, ok = llm.call(f"给孩子介绍一下绘本里的「{name}」{source_hint}。"
                           f"只输出这一句话，不要写\"绘本元素\"这类空话。",
                           max_new_token=80, temperature=0.7)
        text = (got or "").strip().split("\n")[0] if ok else ""
    except Exception:
        text = ""

    if not text:
        text = f"这是{name}，你看它是不是很有意思呀？"

    try:
        from backend.agents.safety.guard import ContentGuard
        g = ContentGuard().check(text)
        if not g.passed:
            text = "这个我们先看看别的好不好？"
    except Exception:
        pass

    if len(_EXPLAIN_CACHE) > 200:
        _EXPLAIN_CACHE.clear()
    _EXPLAIN_CACHE[key] = text
    return text
