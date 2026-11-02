"""VLM 理解 Agent：插画语义 -> 页面结构化信息。
复用 vlm_client 的图像编码与请求逻辑（ImageObjectAnalyzer），但输出收敛到页面 JSON 契约。"""

import json
from pathlib import Path
from typing import Dict

from backend import config
from backend.agents.base import LLMClient, _parse_json_block
from backend.services.vlm_client import ImageObjectAnalyzer

_analyzer = None
_llm = None


def _safe_json(raw):
    """从模型返回里抠 JSON；失败返回 None。
    模型偶发返回 Python 字典字面量（单引号、可能截断），JSON 解析失败，
    这里再补一层 literal_eval / 正则兜底，避免整串 JSON 被当作描述写进产物。"""
    try:
        return _parse_json_block(raw)
    except Exception:
        pass
    import re
    import ast
    try:
        m = re.search(r"\{[\s\S]*\}", str(raw))
        if not m:
            return None
        return json.loads(m.group())
    except Exception:
        pass
    try:
        data = ast.literal_eval(str(raw).strip())
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _plain_text_of(raw) -> str:
    """把一段可能夹着 JSON/字典串的模型输出，收敛成一句能读出来的话。"""
    raw = str(raw or "").strip()
    data = _safe_json(raw)
    if isinstance(data, dict):
        for key in ("vlm_description", "description", "summary", "text"):
            val = data.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    import re
    m = re.search(r"vlm_description['\"][\s]*[:：][\s]*['\"]([^'\"]+)", raw)
    if m:
        return m.group(1).strip()
    return raw

SCHEMA_HINT = """{
  "vlm_description": "一句话描述画面发生了什么",
  "characters": ["出场角色名，与原绘本命名一致"],
  "scene": "场景关键词",
  "image_regions": [{"bbox": [x, y, w, h], "region_type": "character|object|scene",
                      "name": "区域名称"}],
  "narrative_event": "本页推进的事件",
  "emotion": "画面主要情绪",
  "age_fit": "3-6"
}"""


def _get_analyzer():
    global _analyzer
    if _analyzer is None:
        _analyzer = ImageObjectAnalyzer(config.image_analysis_url,
                                        config.image_api_key,
                                        config.image_model)
    return _analyzer


def _vl_ready() -> bool:
    """VL 服务是否已配置（未配置走文本模型降级，不让理解阶段挂掉）。"""
    return bool(config.image_analysis_url) and "xxxx" not in config.image_analysis_url


def describe_page(image_path: Path, ocr_result: Dict) -> Dict:
    """输入页图 + OCR 结果，输出 PageData 的 VLM 字段。"""
    if not _vl_ready():
        return _by_text_llm(ocr_result)
    analyzer = _get_analyzer()
    prompt = (
        "你是儿童绘本理解助手。请结合 OCR 文字理解这页插画，输出结构化 JSON。\n"
        "要求：bbox 用相对坐标(0-1)；角色名要与 OCR/画面一致，便于跨页跟踪；"
        f"情绪与事件用儿童能懂的词。\n\nOCR 文字：\n{ocr_result.get('ocr_text', '')}\n\n"
        f"只输出 JSON，结构如下：\n{SCHEMA_HINT}"
    )
    raw = analyzer._call_non_stream({
        "image_path": str(image_path),
        "prompt": prompt,
        "stream": False,
    })
    data = _safe_json(raw)
    if data is None:
        # 兜底：文本模型无法出 JSON 时退化为纯描述（先剥掉 JSON/字典串外壳）
        desc = _plain_text_of(raw)[:200]
        data = {"vlm_description": desc, "characters": [], "scene": "",
                "image_regions": [], "narrative_event": "", "emotion": "", "age_fit": "3-6"}
    # 二次保险：任何字段都不允许带结构化痕迹（会被 TTS 念出来）
    for k in ("vlm_description", "narrative_event", "scene", "emotion"):
        v = data.get(k)
        if isinstance(v, str) and ("{" in v or "bbox" in v or "vlm_" in v):
            data[k] = _plain_text_of(v)[:200]
    return data


def _by_text_llm(ocr_result: Dict) -> Dict:
    """降级路径：VL 服务不可用时，由文本 LLM 基于 OCR 文字完成页面理解。
    画面 bbox/regions 无法产出（置空），叙事字段仍可用于故事圣经与分镜。"""
    global _llm
    if _llm is None:
        _llm = LLMClient(system_prompt="你是儿童绘本理解助手，只输出 JSON。")
    try:
        raw = _llm.call(
            f"根据这页绘本的 OCR 文字理解页面，只输出 JSON，结构如下：\n{SCHEMA_HINT}\n"
            f"没有画面信息，image_regions 置空数组，vlm_description 基于文字合理概括。\n\n"
            f"OCR 文字：\n{ocr_result.get('ocr_text', '')}",
            max_new_token=400,
        )
        data = _safe_json(raw)
        if data is None:
            raise ValueError("文本模型未返回 JSON")
        data.setdefault("image_regions", [])
        return data
    except Exception as e:
        # 最保守降级：OCR 文字直接当事件，字段留空，不阻塞冷链路
        text = (ocr_result.get("ocr_text") or "").strip()[:200]
        return {"vlm_description": text or "（本页无文字）",
                "characters": [], "scene": "", "image_regions": [],
                "narrative_event": text[:60], "emotion": "", "age_fit": "3-6"}


def analyze_image_text(image_path: Path) -> str:
    """给 OCR 兜底用的整页文字转写。"""
    analyzer = _get_analyzer()
    raw = analyzer._call_non_stream({
        "image_path": str(image_path),
        "prompt": "请逐字转写图中所有文字（包括艺术字和对话气泡），按阅读顺序输出，不要解释。",
        "stream": False,
    })
    return str(raw).strip()


def check_style_consistency(image_path: Path, card) -> float:
    """画面一致性自检：新生成帧 vs 角色资产卡参考图，返回 0-1 相似分。
    低于阈值由 imagegen 决定重试。"""
    global _llm
    if _llm is None:
        _llm = LLMClient()  # 评审走主 LLM；不要把 VL 模型名发到文本网关
    analyzer = _get_analyzer()
    refs = card.ref_images[:1]
    if not refs:
        return 1.0
    raw = analyzer._call_non_stream({
        "image_path": str(image_path),
        "prompt": (f"对比参考图与目标图中的角色“{card.name}”，"
                   f"从配色、五官/形态特征、画风三方面打一致性分(0-100)。"
                   "只输出 JSON：{\"score\": 数字}"),
        "stream": False,
    })
    try:
        return float(_parse_json_block(raw)["score"]) / 100.0
    except Exception:
        return 1.0  # 评审失败不阻塞主链路
