"""画面生成 Agent（创新点②风格一致性）：
1) 注入角色资产卡：参考图 + identity_tokens + style_prompt 作为固定约束
2) 传入上一页关键帧（首尾帧衔接的前半段）
3) 生成后跑一致性自检，低于阈值自动重试，超限降级用原图
"""

import base64
import os
import shutil
import time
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


_REDRAW_NEGATIVE = (
    "text, letters, words, handwriting, calligraphy, speech bubble, caption, "
    "comic panel, manga layout, split panels, frames, borders, watermark, "
    "文字, 字母, 手写体, 书法, 对话气泡, 台词框, 漫画分格, 分栏, 画框, 边框, 水印, "
    "pseudo text, gibberish characters, fake letters, 乱码, 假字, "
    "black band, black bar, 黑边, 黑块, "
    "plush toy, teddy bear, mascot, 玩偶, 泰迪熊, 吉祥物, "
    "oversized head, bobblehead, 大头娃娃, "
    "extra legs, extra limb, three legs, third leg, four legs, "
    "extra foot, extra boot, duplicated legs, fused legs, "
    "三条腿, 四条腿, 多余腿, 多一只脚, 多一只靴子, 腿部粘连, 肢体粘连, "
    "realistic eyes, teeth, creepy face, 写实眼球, 牙齿, 恐怖"
)


def _gender_cn(card: CharacterCard) -> str:
    """从角色卡推断中文性别称呼，写进中文提示词里。

    只写"两个孩子"时，模型会把穿毛衣背带裤的那个画成男孩；角色卡里
    其实写的是 girl，但中文提示词没体现。补一个"女孩/男孩"能明显稳住。
    """
    t = f"{card.name} {card.identity_tokens}".lower()
    if any(w in t for w in ("girl", "女孩", "妹妹", "姐姐", "小姑娘")):
        return "女孩"
    if any(w in t for w in ("boy", "男孩", "弟弟", "哥哥", "小男孩")):
        return "男孩"
    return ""


def _redraw_prompt(page, shot: Dict, on_page: List[CharacterCard],
                   palette: str) -> str:
    """纯文生图重绘用的提示词：只描述「这一页发生什么」，不拼通用模板。

    模板（FACE_GUARD/BODY_GUARD）是给图生图设计的：有底图压着，
    里面列举的"太阳/云朵/星星/月亮"不会被当真。纯文生图没有底图，
    那些名词会被直接画出来——实测要"室内搭积木"，出的是晴天草地+红气球+星星。
    所以这里改成按场景、人物、动作、构图逐项写实。
    """
    if on_page:
        # 逐个点名：纯文生图对"多个角色"的控制很弱，只写角色名时模型常只画一个，
        # 临时再补一只玩偶熊凑数。性别/年龄也一并写进中文，别只靠英文 token。
        desc = []
        for c in on_page:
            g = _gender_cn(c)
            desc.append(f"{c.name}（{g + '，' if g else ''}{c.identity_tokens}）")
        who = "、".join(desc)
        chars = f"画面中共有 {len(on_page)} 个角色：{who}。"
        count_rule = f"画面里恰好是这 {len(on_page)} 个角色，构图以他们为主。"
    else:
        chars = "画面主角是原绘本里的主人公。"
        count_rule = "构图以故事主人公为主。"
    scene = (page.scene or "").strip()
    story = (shot.get("narration") or shot.get("event")
             or getattr(page, "narrative_event", "") or "").strip()
    mood = (getattr(page, "emotion", "") or "").strip()
    # 重要：这里**不能写**"不要文字/不要分栏/无边框"这类否定句。
    # 扩散模型对否定免疫，而且句中名词会直接变成画面内容——实测写了
    # "不要出现文字、字幕、文字框；不分格、不分栏"，结果整页被画成带手写体
    # 和四格漫画分栏的版面。正确做法是只做正向描述，把"文字/分栏/水印"
    # 全交给 negative_prompt。
    parts = [
        "儿童绘本水彩插画，温暖明亮的色调，柔和自然的光线，圆润可爱的造型，手绘质感。",
        f"场景：{scene}。" if scene else "",
        f"画面内容：{story}",
        chars,
        count_rule,
        "角色都是具有真实儿童体态的男孩女孩：有头发、脸、躯干和四肢，"
        "头身比约 1:4，全身或大半身入画，五官简洁童趣（圆点眼睛、小弧线嘴巴）。",
        "角色与道具保持真实的接触关系：手里拿的就画在手上，坐着的就坐在上面。",
        "室内环境温暖整洁，光线柔和明亮。",
        f"配色参考：{palette}。" if palette else "",
        f"情绪氛围：{mood}。" if mood else "",
        "构图：主要人物位于画面中央，占画面主要面积，背景简洁，突出主体。",
        "整幅画面是一张完整的手绘水彩插画，边缘自然晕染，铺满整个画幅。",
    ]
    return "".join(p for p in parts if p)


def generate(page: PageData, shot: Dict, cards: List[CharacterCard],
             out_dir: Path, prev_frame: Optional[Path] = None) -> Optional[Path]:
    mode = os.environ.get("KEYFRAME_MODE", "").strip().lower()

    # 原画直通模式（KEYFRAME_MODE=original）：把原页直接当关键帧，不做 AI 重绘。
    # 用于"分级读物"这类多宫格版式——一页里并排 4~6 个独立小场景，图生图会把它们
    # 揉成一张混乱的大图；原画本身是插画师作品，重绘只会掉质量。动效交给 videogen
    # 的 Ken Burns 推拉，画面保持原样。
    if mode == "original":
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
    # redraw 下连角色裁片都不读：裁片本身就是从原插画上裁下来的像素，读它、编码它
    # 都算"基于绘本原图"。角色一致性只靠 identity_tokens 的文字描述 + 全书角色表。
    use_ref = mode != "redraw"
    ref_b64 = None
    style_parts = []
    for c in on_page:
        style_parts.append(f"角色“{c.name}”：{c.identity_tokens}")
        if use_ref and c.ref_images and ref_b64 is None:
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
    if mode == "redraw":
        # 纯文生图重绘（KEYFRAME_MODE=redraw）：**不给任何底图**。
        # 用户明确要求「不基于绘本原图、AI 重新绘制」——只要传了原页/上一页/
        # 角色裁片，模型就会照抄那些像素（黑带、假字、道具悬空都是这么来的），
        # 本质仍是"把插画搬进视频"。这里把底图彻底置空，画面 100% 由文字
        # 描述 + 角色卡 + 画风护栏重新生成。角色一致性靠 identity_tokens 与
        # 全书角色表，而不是靠喂图。
        #
        # 配色也**不从原页取样**：`_palette_hint` 要读原图量化颜色，虽然只是
        # 几个色值文本，但"不基于绘本原图"就该连这一步也不做——重绘的意义
        # 就是让 AI 重新决定配色，画风统一即可，不必复刻原书色板。
        init_b64, init_strength, init_kind = None, 0.0, "无底图（纯文生图）"
        palette = ""
    else:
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

    # redraw 要连撞限流（429 IPM limit）时多给几次机会：整本连续出图很容易
    # 触发每分钟请求数上限，退避后基本都能出。
    attempts = config.image_max_retry + 1
    if mode == "redraw":
        attempts = max(attempts, 6)
    for attempt in range(attempts):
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
        if mode == "redraw":
            params["raw_prompt"] = _redraw_prompt(page, shot, on_page, palette)
            params["negative_prompt"] = _REDRAW_NEGATIVE
            # 成片是 1280x720。出方图再塞进 16:9 画布，两侧只能靠模糊背景填，
            # 画面主体缩成中间一条，很难看；Kolors 支持直接出 1280x720。
            params["image_size"] = "1280x720"
        try:
            result = gen.call(params)
            if not result.get("success"):
                # 429 限流：退避再试，别在限流窗口里连续撞
                time.sleep(6 + attempt * 6)
                continue
        except Exception as e:
            hint = str(e)
            if "429" in hint or "rate" in hint.lower() or "限流" in hint:
                time.sleep(6 + attempt * 6)
            continue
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
    if mode == "redraw":
        # 关键：重绘失败**不能**退回原页插图——那会把插画像素混进成片，
        # 正是用户明确禁止的"从插画上截图做动画"。返回 None 让上层跳过该页。
        print(f"[imagegen] 第{page.page_no}页纯文生图重绘失败（不回落原画）")
        return None
    # 彻底降级：用原页图当关键帧（配 Ken Burns 动效，仍是"动起来"的）
    return Path(page.image_path)


def _rename(src: Path, dst: Path) -> Path:
    try:
        return src.replace(dst)
    except Exception:
        return src
