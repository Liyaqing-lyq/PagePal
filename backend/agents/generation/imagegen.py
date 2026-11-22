"""画面生成 Agent（创新点②风格一致性）：
1) 注入角色资产卡：参考图 + identity_tokens + style_prompt 作为固定约束
2) 传入上一页关键帧（首尾帧衔接的前半段）
3) 生成后跑一致性自检，低于阈值自动重试，超限降级用原图
"""

import base64
import os
import shutil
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


_HUE_NAMES = ((15, "红"), (40, "橙"), (65, "黄"), (95, "黄绿"), (150, "绿"),
              (190, "青绿"), (215, "天蓝"), (255, "蓝"), (290, "紫"),
              (330, "粉"), (360, "红"))


def _hue(r: int, g: int, b: int) -> float:
    mx, mn = max(r, g, b), min(r, g, b)
    if mx == mn:
        return 0.0
    if mx == r:
        return (60 * ((g - b) / (mx - mn))) % 360
    if mx == g:
        return 60 * ((b - r) / (mx - mn) + 2)
    return 60 * ((r - g) / (mx - mn) + 4)


def _hue_name(h: float, sat: float) -> str:
    return "灰" if sat < 0.12 else next(n for lim, n in _HUE_NAMES if h <= lim)


def _palette_hint(path: str) -> str:
    """从原页取主色 + 一个点缀色，写成"色名 #色值"。

    主色按面积排；气球、蘑菇伞这类道具面积很小但饱和度高，
    按面积永远选不上，所以单独再挑一个最饱和的色相当点缀色。
    模型对"红气球"这种文字不敏感，给具体色值更管用。
    """
    try:
        import numpy as np
        from PIL import Image
        with Image.open(text_erase.clean_if_page(path)) as im:
            arr = np.asarray(im.convert("RGB").resize((200, 200))).astype("int16")
        flat = arr.reshape(-1, 3)
        mx, mn = flat.max(1), flat.min(1)
        sat = np.where(mx == 0, 0.0, (mx - mn) / np.maximum(mx, 1))
        keep = (mx <= 242) | (mn <= 232)          # 去掉近白纸底
        keep &= mx >= 28                           # 去掉近黑线条
        flat, sat = flat[keep], sat[keep]
        if not len(flat):
            return ""

        # 主色：量化后按 "面积 × 饱和度" 排，再按色相去重
        q = Image.fromarray(flat.reshape(-1, 1, 3).astype("uint8")).quantize(colors=16)
        pal = q.getpalette()[: 16 * 3]
        out, used = [], []
        for cnt, idx in sorted(q.getcolors() or [], reverse=True):
            r, g, b = pal[idx * 3: idx * 3 + 3]
            s = 0.0 if max(r, g, b) == 0 else (max(r, g, b) - min(r, g, b)) / max(r, g, b)
            h = _hue(r, g, b)
            if any(min(abs(h - u), 360 - abs(h - u)) < 30 for u in used):
                continue
            used.append(h)
            out.append((f"{_hue_name(h, s)} #{r:02X}{g:02X}{b:02X}", h))
            if len(out) == 3:
                break

        # 点缀色：高饱和像素里占比最大的那个色相（红气球就靠这一步保住）。
        # 要挑"还没被主色占用的色相"，否则太阳的黄色会把红气球挤掉。
        vivid = sat >= 0.5
        if vivid.sum() >= 20:
            hues = np.array([_hue(*p) for p in flat[vivid]])
            bins = np.floor(hues / 30).astype(int) % 12
            cnt = np.bincount(bins, minlength=12)
            for b_idx in cnt.argsort()[::-1]:
                if cnt[b_idx] < 10:
                    break
                centre = b_idx * 30 + 15
                if any(min(abs(centre - u), 360 - abs(centre - u)) < 30 for u in used):
                    continue
                sel = flat[vivid][bins == b_idx]
                r, g, b = (int(v) for v in np.median(sel, axis=0))
                s = 0.0 if max(r, g, b) == 0 else (max(r, g, b) - min(r, g, b)) / max(r, g, b)
                out.append((f"点缀色 {_hue_name(_hue(r, g, b), s)} #{r:02X}{g:02X}{b:02X}", centre))
                break
        return "、".join(t for t, _ in out)
    except Exception:
        return ""


_CHILD_WORDS = ("child", "boy", "girl", "kid", "小孩", "孩子", "男孩", "女孩", "小人", "孩童")
_ANIMAL_WORDS = ("bear", "rabbit", "fox", "cat", "dog", "hedgehog", "bird", "mouse", "duck",
                 "pig", "熊", "兔", "狐", "猫", "狗", "刺猬", "鸟", "鼠", "鸭", "猪")


def _child_like(card: CharacterCard) -> bool:
    """判断这张卡描述的是"人类小孩"。

    只有全书都是人类小孩，才允许把他们的外观合并成同一个孩子——
    刺猬/兔子这类动物角色不能合并，否则会把两种动物画成同一个。
    """
    text = f"{card.name} {card.identity_tokens}".lower()
    if any(w in text for w in _ANIMAL_WORDS):
        return False
    return any(w in text for w in _CHILD_WORDS)


def generate(page: PageData, shot: Dict, cards: List[CharacterCard],
             out_dir: Path, prev_frame: Optional[Path] = None) -> Optional[Path]:
    # 原画直通模式（KEYFRAME_MODE=original）：把原页直接当关键帧，不做 AI 重绘。
    # 用于"分级读物"这类多宫格版式——一页里并排 4~6 个独立小场景，图生图会把它们
    # 揉成一张混乱的大图；原画本身是插画师作品，重绘只会掉质量。动效交给 videogen
    # 的 Ken Burns 推拉，画面保持原样。
    if os.environ.get("KEYFRAME_MODE", "").strip().lower() == "original":
        page_dir = out_dir / "keyframes"
        page_dir.mkdir(parents=True, exist_ok=True)
        dst = page_dir / f"p{page.page_no:03d}_orig.png"
        try:
            src = Path(page.image_path)
            # 赛题水印擦除版优先：pages_edit 与原图同尺寸，OCR 框仍然对得上，
            # 这样成片与关键帧都不再带"仅供赛题使用"的斜向水印。
            edited = out_dir / "pages_edit" / src.name
            if edited.exists():
                src = edited
            shutil.copyfile(src, dst)
            print(f"[imagegen] 第{page.page_no}页使用原画"
                  f"（{'去水印版' if src == edited else '原页'}，KEYFRAME_MODE=original）")
            return dst
        except Exception as e:
            print(f"[imagegen] 第{page.page_no}页原画直通失败，回落重绘: {e}")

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
    # 无字绘本里同一个孩子会被逐页叫成"小男孩/小女孩/小人儿"，各建一张卡；
    # 按页取卡会让同一本书里孩子换脸、甚至被画成小熊。这里统一以第一次
    # 出现的卡为外观基准（仅当全书的卡都是"人类小孩"时才这么做，不碰动物角色）。
    if len(on_page) == 1 and len(cards) > 1 and all(_child_like(c) for c in cards):
        anchor = min(cards, key=lambda c: c.first_seen_page)
        if anchor.name != on_page[0].name:
            style_parts.append(f"各页画的是同一个主角，外观与“{anchor.name}”一致：{anchor.identity_tokens}")
    # 只给出本页角色时，模型会自己加人（海边凭空多出个小孩、树林里多出只熊）。
    # 把全书角色表一并给它，它就有了"该出现谁"的完整上下文。
    if len(cards) > 1:
        style_parts.append("本书角色表：" + "、".join(c.name for c in cards[:4]))
    style_hint = "；".join(style_parts) or "画风保持与绘本一致"
    overall_style = on_page[0].style_prompt if on_page else "温馨水彩绘本画风"

    best_frame, best_score = None, -1.0
    # 底图优先级：本页整页原图 > 上一页关键帧 > 角色裁片。
    # 早先是"上一页优先"，结果每页的构图都被上一页覆盖——《红气球》第 3 页本来
    # 是"气球卡在树上"，重绘成了又一张站着的孩子；《小雨滴》第 2 页的"大海+云朵妈妈"
    # 也变成了沙地上两个孩子。原页里角色本来就是同一个插画师画的，以原页为底，
    # 构图、头身比、道具颜色、角色长相全都在，模型只做风格化。
    # 角色裁片只有头肩大小，放大到 1024 会把头画成占满画面，只当身份参考、不当底图。
    init_b64, init_strength, init_kind = _encode(str(page.image_path)), 0.55, "原页"
    if not init_b64 and prev_frame:
        init_b64, init_strength, init_kind = _encode(str(prev_frame)), 0.6, "上一页"
    if not init_b64 and ref_b64:
        init_b64, init_strength, init_kind = ref_b64, 0.5, "角色卡"
    palette = _palette_hint(str(page.image_path))

    for attempt in range(config.image_max_retry + 1):
        params = {
            "story_text": shot.get("narration", ""),
            "story_title": f"第{page.page_no}页：{shot.get('event', '')}",
            "main_role": "、".join(c.name for c in on_page) or "原绘本角色",
            "scene": page.scene,
            "paragraph_index": page.page_no,
            "session_dir": str(out_dir),
            "prev_image_base64": init_b64,
            "strength": init_strength,
            "palette_hint": palette,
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
