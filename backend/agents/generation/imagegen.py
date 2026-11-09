"""画面生成 Agent（创新点②风格一致性）：
1) 注入角色资产卡：参考图 + identity_tokens + style_prompt 作为固定约束
2) 传入上一页关键帧（首尾帧衔接的前半段）
3) 生成后跑一致性自检，低于阈值自动重试，超限降级用原图
"""

import base64
from pathlib import Path
from typing import Dict, List, Optional

from backend import config
from backend.schemas import CharacterCard, PageData
from backend.services import text_erase
from backend.services.image_client import create_image_generator

_generator = None


def _get_generator():
    global _generator
    if _generator is None:
        _generator = create_image_generator(config.text2image_url,
                                            config.text2image_api_key,
                                            config.text2image_model)
    return _generator


def _encode(path: str) -> Optional[str]:
    try:
        # 原页/参考图上还印着正文，直接喂给图生图会被抄成"假字"；
        # 统一换成抹过字的那一版（同一张图有缓存，不会重复算）。
        return base64.b64encode(Path(text_erase.clean_if_page(path)).read_bytes()).decode()
    except Exception:
        return None


def generate(page: PageData, shot: Dict, cards: List[CharacterCard],
             out_dir: Path, prev_frame: Optional[Path] = None) -> Optional[Path]:
    gen = _get_generator()
    page_dir = out_dir / "keyframes"
    page_dir.mkdir(parents=True, exist_ok=True)

    # 角色卡约束：参考图 + 特征 token + 画风
    on_page = [c for c in cards if c.name in page.characters]
    ref_b64 = None
    style_parts = []
    for c in on_page:
        style_parts.append(f"角色“{c.name}”：{c.identity_tokens}")
        if c.ref_images and ref_b64 is None:
            ref_b64 = _encode(c.ref_images[0])
    style_hint = "；".join(style_parts) or "画风保持与绘本一致"
    overall_style = on_page[0].style_prompt if on_page else "温馨水彩绘本画风"

    best_frame, best_score = None, -1.0
    for attempt in range(config.image_max_retry + 1):
        params = {
            "story_text": shot.get("narration", ""),
            "story_title": f"第{page.page_no}页：{shot.get('event', '')}",
            "main_role": "、".join(c.name for c in on_page) or "原绘本角色",
            "scene": page.scene,
            "paragraph_index": page.page_no,
            "session_dir": str(out_dir),
            "prev_image_base64": (_encode(str(prev_frame)) if prev_frame else None) or ref_b64,
            "style_prompt": overall_style,
            "role_hint": style_hint,
        }
        try:
            result = gen.call(params)
            if not result.get("success"):
                continue
        except Exception:
            continue  # 服务未配置/调用失败：直接走降级，不让生成阶段挂掉
        frame = Path(result["image_paths"][0])
        frame = _rename(frame, page_dir / f"p{page.page_no:03d}_a{attempt}.png")
        # 一致性自检（VL 对比角色卡）
        score = 1.0
        if on_page:
            try:
                from backend.agents.understanding.vlm_agent import check_style_consistency
                score = check_style_consistency(frame, on_page[0])
            except Exception:
                score = 1.0  # 自检不可用时不阻塞主链路
        if score >= 0.75:
            return frame
        if score > best_score:
            best_frame, best_score = frame, score

    if best_frame is not None:
        return best_frame
    # 彻底降级：用原页图当关键帧（配 Ken Burns 动效，仍是"动起来"的）
    return Path(page.image_path)


def _rename(src: Path, dst: Path) -> Path:
    try:
        return src.replace(dst)
    except Exception:
        return src
