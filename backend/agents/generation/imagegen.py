"""画面生成 Agent（创新点②风格一致性）。

三种关键帧来源（KEYFRAME_MODE）：

- `ref`（默认推荐）：以**本页原图**为参考图做重绘。
  人物长相、画风、配色直接从原图继承，文字提示只负责"这一页发生什么"。
  这是唯一能同时保证「页间画风统一」和「同一角色始终一张脸」的做法：
  原书本身就是同一个插画师画的，参考图就是最可靠的视觉锚点。
- `redraw`：纯文生图，不给任何底图。画风靠文字描述，人物靠角色卡文字，
  稳定性明显低于 `ref`，仅在参考图不可用时兜底。
- `original`：原画直通（把插画裁进视频），用户已明确不要这条路，仅留作对照。

无论哪种模式，`ref`/`redraw` 都不会把原图像素直接当画面：成片里的每一帧
都是重新生成的。参考图只提供"画成什么样"的约束，不提供"画什么"的像素。

生成后统一过 `frame_check` 验收：角色身份、物种、动作、数量、情绪、
有无文字、画风逐项核对；不合格带着问题清单重画，最多 3 次。
"""

import base64
import json
import os
import re
import shutil
import time
from pathlib import Path
from typing import Dict, List, Optional

from backend import config
from backend.agents.generation import frame_check
from backend.agents.generation.visual_plan import build_page as build_visual_plan
from backend.agents.understanding import visual_bible as vb
from backend.schemas import CharacterCard, PageData
from backend.services import text_erase
from backend.services.image_client import create_image_generator

_generator = None


def _get_generator():
    global _generator
    if _generator is None:
        _generator = create_image_generator(config.text2image_url,
                                            config.text2image_api_key,
                                            config.text2image_model,
                                            getattr(config, "text2image_edit_model", ""))
    return _generator


def _encode(path: str) -> Optional[str]:
    try:
        # 原页/参考图上还印着正文，直接喂给模型会被抄成"假字"；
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


_CN_ORD = ("一", "二", "三", "四", "五", "六", "七", "八", "九", "十")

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
    "quotation marks, punctuation marks, stray symbols, 引号, 标点符号, 散落字符, "
    "comic panel, manga layout, split panels, frames, borders, watermark, "
    "文字, 字母, 手写体, 书法, 对话气泡, 台词框, 漫画分格, 分栏, 画框, 边框, 水印, "
    "pseudo text, gibberish characters, fake letters, 乱码, 假字, "
    "black band, black bar, 黑边, 黑块, "
    "multi-panel layout, separate panels, collage, split panels, inset frames, "
    "多宫格, 拼贴, 分格, 插图画中画, "
    "scattered blocks, extra blocks, pile of blocks, 满地的积木, 多余积木, "
    "plush toy, teddy bear, mascot, 玩偶, 泰迪熊, 吉祥物, "
    "oversized head, bobblehead, 大头娃娃, "
    "extra legs, extra limb, three legs, third leg, four legs, "
    "extra foot, extra boot, duplicated legs, fused legs, "
    "extra hands, extra arms, three hands, third hand, three arms, third arm, "
    "detached hand, floating hand, extra fingers, six fingers, "
    "三条腿, 四条腿, 多余腿, 多一只脚, 多一只靴子, 腿部粘连, 肢体粘连, "
    "三只手, 第三只手, 三只胳膊, 多余的手, 多余的胳膊, 六根手指, 断手, "
    "floating characters, hovering in mid air, upside down, tilted horizon, "
    "人物悬空, 浮在空中, 画面倒置, 地平线倾斜, "
    "rice ball, rice dumpling, glutinous rice, onigiri, food, dessert, "
    "饭团, 米团, 糯米团, 食物, 甜点, "
    "realistic eyes, teeth, creepy face, 写实眼球, 牙齿, 恐怖, "
    "line art only, uncoloured sketch, blank white background, monochrome, "
    "sepia filter, orange color cast, 线稿, 未上色, 空白背景, 单色, 橙色滤镜, "
    "digital painting, airbrush, vector art, 3d render, smooth glossy gradient, "
    "flat cel shading, plastic texture, 数字绘画, 扁平色块, 矢量风, 三维渲染"
)

# 该悲伤/生气/委屈的页，模型仍会画成微笑——参考图里的人物是笑着的，
# 编辑模型的"保持人物一致"会把笑容一起继承。正向描述"嘴角向下"经常压不住，
# 必须同时在 negative 里排除笑容本身（只在负面情绪的页追加，不能全局加）。
_NEG_SMILE = (
    "smiling, smile, grin, grinning, laughing, open laughing mouth, teeth showing, "
    "happy cheerful face, sparkling happy eyes, 微笑, 笑容, 大笑, 露齿笑, 开心表情"
)
# 单人镜头里多出一个人：多格版式页（第 3 页原页是四格同一个人）最容易被
# 模型当成"四个不同的小孩"，生成出两三个人并排。
_NEG_EXTRA_PERSON = (
    "second child, extra child, extra person, duplicated character, two children, "
    "crowd, group of children, 多出来的人, 多余人物, 两个小孩, 一群孩子"
)
# "累得满头大汗"被画成流泪：鼻子两边的汗珠和眼泪在这个画风里几乎同形，
# 只要提示词里有"哭/难过/累"，模型就会顺手加两道泪。该流汗的页必须显式排除眼泪。
_NEG_TEARS = (
    "tears, teardrop, teardrops, crying, weeping, sobbing, tears streaming down, "
    "wet eyes, sad crying face, 眼泪, 泪珠, 泪痕, 大哭, 哭泣, 哭脸"
)
# 数学启蒙页的核心信息是"塔上有几块"。模型数不准，还会在旁边补一堆散积木，
# 孩子一数就数错。这类页面必须把"只有塔上这些、别处没有积木"写死。
_NEG_EXTRA_BLOCKS = (
    "loose blocks on the floor, scattered blocks, pile of blocks beside the tower, "
    "blocks in the background, extra blocks, more blocks, 地上散落的积木, 旁边一堆积木, "
    "多余的积木, 背景里的积木"
)
# 室内页被画成草地：第 3 页原页是白底四格，模型却把"小孩+积木"补成了户外草地。
# scene_en 里那句 "no grass" 是正向句，压不住，必须在 negative 里点名。
_NEG_OUTDOOR = (
    "grass, meadow, lawn, garden, outdoor scenery, blue sky, clouds, 草地, 草坪, "
    "户外, 野外, 蓝天, 白云"
)


def _neg_for(plan: Dict, on_page: List[CharacterCard]) -> str:
    """按这一页的具体情况拼 negative_prompt。"""
    neg = _REDRAW_NEGATIVE
    emo = f"{plan.get('emotion_en') or ''} {plan.get('emotion_show_cn') or ''}".lower()
    sad = any(w in emo for w in ("sad", "cry", "crying", "tear", "sob", "angry",
                                 "anger", "frown", "upset", "worried", "glare",
                                 "sulk", "strained", "startled", "surprised",
                                 "难过", "伤心", "生气", "哭", "委屈", "皱眉", "惊"))
    if plan.get("no_smile") or sad:
        neg = neg + ", " + _NEG_SMILE
    if len(on_page) <= 1:
        neg = neg + ", " + _NEG_EXTRA_PERSON
    if plan.get("no_tears"):
        neg = neg + ", " + _NEG_TEARS
    if str(plan.get("count_layout") or "").lower() == "tower":
        neg = neg + ", " + _NEG_EXTRA_BLOCKS
    # 场景是室内（地板/房间），但模型很爱把"小孩+积木"补成户外草地；
    # 只有场景本身是草地（第 7 页右镜头）时才不追加。
    scene_l = f"{plan.get('scene_en') or ''} {plan.get('scene_cn') or ''}".lower()
    if re.search(r"indoor|room|floor|home|室内|地板|房间", scene_l) \
            and not re.search(r"grass|meadow|indoor.*outdoor|草地|草坪", scene_l):
        neg = neg + ", " + _NEG_OUTDOOR
    return neg


def _gender_cn(card: CharacterCard) -> str:
    """从角色卡推断中文性别称呼，写进提示词里。

    只写"两个孩子"时，模型会把穿毛衣背带裤的那个画成男孩；角色卡里
    其实写的是 girl，但中文提示词没体现。补一个"女孩/男孩"能明显稳住。
    """
    t = f"{card.name} {card.identity_tokens}".lower()
    if any(w in t for w in ("girl", "女孩", "妹妹", "姐姐", "小姑娘")):
        return "女孩"
    if any(w in t for w in ("boy", "男孩", "弟弟", "哥哥", "小男孩")):
        return "男孩"
    return ""


def _char_line(card: CharacterCard, bible: Dict) -> str:
    """一个角色在提示词里的描述：物种优先，外形其次，名字只当称呼。

    「黄米团」这类名字是狗的**名字**，早期角色卡把它当成"黄色糯米团"，
    生成出来就是个饭团。这里先写物种再写外形，名字只作指代。
    """
    info = vb.get(bible, card.name) or {}
    species = (info.get("species_cn") or "").strip()
    look = (info.get("appearance_cn") or "").strip() or card.identity_tokens
    if species and "人" not in species and "小孩" not in species:
        return (f"{card.name} 是一只{species}（{look}）——"
                f"“{card.name}”只是它的名字，要画成{species}本身")
    gender = info.get("gender") or _gender_cn(card)
    head = f"{card.name}（{gender + '，' if gender else ''}{species or '人类小孩'}，{look}）"
    return head


_WEATHER_RE = re.compile(
    r"\b(?:on|in)\s+a\s+(?:rainy|sunny|snowy|windy|cloudy|stormy)\s+day\b"
    r"|\b(?:rainy|sunny|snowy|windy|cloudy|stormy)\s+day\b"
    r"|\b(?:at|in\s+the)\s+(?:night|morning|evening|afternoon)\b", re.I)
_INDOOR_RE = re.compile(
    r"\b(?:indoor|indoors|inside|interior|room|living\s+room|floor|home|house|bedroom)\b",
    re.I)


def _clean_scene(scene: str) -> str:
    """把"叙事背景"从"画面描述"里剥掉。

    实测教训：第 2 页的 scene_en 是 "indoor floor on a rainy day"，模型抓住
    rainy day 就画成雨中户外草地，室内地板和积木全丢——天气是故事时间背景，
    不该出现在画面描述里。室内场景再补一句硬约束，把天空/雨/草地挡掉。
    """
    s = _WEATHER_RE.sub("", scene or "").strip(" ,.;")
    s = re.sub(r"\s{2,}", " ", s)
    s = re.sub(r"\s+([,.;])", r"\1", s).strip()
    if _INDOOR_RE.search(s):
        s += (" Interior scene only: walls, floor and furniture fill the frame; "
              "no sky, no rain, no grass, no outdoor scenery.")
    return s


_ITEM_EN = {"积木块": "wooden blocks", "积木": "wooden blocks", "气球": "balloons",
            "花": "flowers", "小花": "flowers", "卡片": "cards", "生日卡片": "birthday cards",
            "小木门": "small wooden doors", "小木窗": "small wooden windows",
            "积木塔": "block towers"}


def _ref_prompt(page: PageData, plan: Dict, on_page: List[CharacterCard],
                bible: Dict, issues: Optional[List[str]] = None) -> str:
    """参考图重绘的提示词：短、直接、英文为主。

    实测结论（同一页反复对比）：给 Qwen-Image-Edit 一长段带【分节标题】的中文
    结构化提示，模型会挑着画、经常漏掉关键动作（打喷嚏、城堡倒都没画）；
    换成 3~5 句直接的英文编辑指令后，动作和表情都准确到位。
    所以这里只保留：画风一句、角色一句、场景一句、动作一句、数量一句、情绪一句。

    否定词（文字、分栏、多余肢体）仍然只放在 negative_prompt，不写进正向描述。
    """
    style = (bible or {}).get("style_en") or ("soft watercolour children's picture book, "
                                              "visible paper texture, warm palette")
    parts = [f"Redraw this picture-book illustration as ONE new single scene, 16:9 landscape, "
             f"in the exact hand-drawn children's-book style: {style}."]
    # 画风必须写得比"参考图"更具体：实测参考图是室内平涂时，模型会把整页
    # 画成扁平数字插画，和隔壁草地页的水彩完全不像同一本书。
    parts.append("Style: thick soft ink outlines around characters and objects, "
                 "translucent watercolor washes on white paper, visible paper grain and "
                 "brush strokes, warm muted palette, hand-painted picture-book look. "
                 "Not digital airbrush, not vector art, not 3D render, no smooth glossy gradients.")

    if on_page:
        desc = []
        for c in on_page:
            info = vb.get(bible, c.name) or {}
            look = info.get("appearance_en") or c.identity_tokens
            sp = info.get("species") or "human"
            if sp in ("human", "人") and info.get("gender") in ("女", "female"):
                look = "a little girl, " + look
            elif sp not in ("human", "人", "object"):
                look = f"a {sp}, " + look
            desc.append(f"{c.name} — {look}")
        # "same faces" 会让模型连参考图的表情一起照抄：p007 原页两个女孩本来
        # 就低着头难过，文字却写成了"smile"，结果反而画成笑脸。身份一致指的是
        # 脸型/发型/衣服一致，表情由这一页的情绪单独决定。
        parts.append("Keep these characters exactly as in the reference (same face shape, "
                     "hair and clothes), but repaint their facial expressions as described "
                     "below: " + "; ".join(desc) + ".")
        # 编辑模型拿到"人物大、道具少"的参考图时，会把人物放大成占满画幅的巨人。
        # 这句正向比例约束 + negative 里的 giant/close-up 一起用。
        parts.append("Keep the same child proportions as in the reference: full body visible, "
                     "head about one quarter of body height, characters standing on the floor "
                     "in a normal room scale.")
        # 实测教训（第 12 页）：描写"指着城堡"时，编辑模型在两只撑地的手之外
        # 又补了第三只举起的手。编辑模型对手的数量没有常识，必须像数积木一样
        # 把"两只手"写死，并且要求它画完自己再数一遍。
        parts.append("Each human child has exactly TWO arms and TWO hands, and exactly "
                     "TWO legs: two shoulders, two arms attached to them, two hands at "
                     "the ends, no third hand, no extra arm, no duplicate or floating "
                     "limb, no six-fingered hand. Count the hands on each child before "
                     "finishing: two, no more and no fewer.")
        if plan.get("limb_lock"):
            # 第 12 页实测：写"指着城堡"会让模型在两只撑地的手之外再补一只
            # 举起来的手。这一页把两只手的落点直接写死，比"不要多画手"更管用
            # （否定句反而会把"多画手"当关键词画出来）。
            parts.append("Limb lock for this page: BOTH hands of each child rest flat "
                         "on the rug in front of her, supporting her body. No hand is "
                         "raised in the air, no finger points at anything, and no hand "
                         "appears anywhere else in the frame.")

    scene_en = _clean_scene((plan.get("scene_en") or plan.get("scene_cn") or "").strip())
    if scene_en:
        parts.append(f"Setting: {scene_en}.")

    action = (plan.get("action_en") or "").strip()
    if not action:
        action = (plan.get("action_cn") or "").strip()
    if action:
        parts.append(f"Action: {action}")

    count = plan.get("count")
    item = (plan.get("count_item") or "").strip()
    if count and item:
        item_en = _ITEM_EN.get(item, item)
        if str(plan.get("count_layout") or "").strip().lower() == "tower":
            # 原文是"一块、两块……搭高高"，积木必须一层层往上叠。
            # 旧文案写 "separated and clearly countable"，模型就摆成一长排/
            # 多米诺骨牌，正是用户反复指出的问题。
            #
            # 只写"exactly N"模型数不准（第 2 页要 5 块画了 9 块）。这里把数字
            # 拼成英文单词再数一遍，并明确"除了塔上这些，房间里没有别的积木"，
            # 让画面里的可数对象唯一——这本是数学启蒙书，数错等于教错。
            words = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five",
                     6: "six", 7: "seven", 8: "eight", 9: "nine", 10: "ten"}
            n = int(count)
            word = words.get(n, str(n))
            parts.append(f"Exactly {n} ({word}) {item_en} are stacked upright one on top "
                         f"of another into ONE tall vertical tower, rising upward like a "
                         f"castle wall, each layer clearly countable from bottom to top. "
                         f"Count the layers before finishing: {word} layers, no more and "
                         f"no fewer. These {word} blocks are the ONLY blocks in the "
                         f"picture — there are no loose or scattered blocks on the floor, "
                         f"no blocks in the background, nothing else to count. They are "
                         f"NOT laid out in a long horizontal row or a line of dominoes.")
            # 只写数字模型会"多叠两块"（要 5 块画成 7 块）。用高度做第二重锚点：
            # 5 块大约到胸口，9 块才过人头，两者不能画成同一座塔。
            if n <= 5:
                parts.append("The tower is SHORT: its top reaches only the child's chest, "
                             "clearly below the child's shoulders. If the tower looks tall, "
                             "there are too many blocks — remove blocks until only "
                             f"{word} remain.")
            else:
                parts.append("The tower is TALL: its top rises just above the child's head, "
                             "and it is built of exactly the number of layers counted above.")
        else:
            parts.append(f"Exactly {int(count)} {item_en} are visible in the scene, "
                         f"separated and clearly countable.")

    if count and item and str(plan.get("count_layout") or "").strip().lower() == "scatter":
        # 第 5 页："积木城堡一倒，积木满地跑。一块、两块……八块"。
        # 这是**倒塌散落**的计数页：塔已经倒了，地上必须正好可数。
        # 旧文案只写 "separated and clearly countable"，模型画了一地二十几块，
        # 孩子数不出"八块"，数学引导就废了。
        words = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five",
                 6: "six", 7: "seven", 8: "eight", 9: "nine", 10: "ten"}
        n = int(count)
        word = words.get(n, str(n))
        parts.append(f"The tower has just collapsed and NOTHING is left standing — no arch, "
                     f"no bridge, no half-built wall. Exactly {n} ({word}) plain rectangular "
                     f"{item_en} lie flat on the wooden floor, spread out in a wide arc "
                     f"across the lower half of the picture, each one separated by a clear "
                     f"gap of bare floor so a child can point at them one by one from left "
                     f"to right. Count them before finishing: {word} blocks, no more and no "
                     f"fewer. Every block is a simple solid cube or brick — no arch-shaped "
                     f"blocks, no blocks with window or door holes, no letter-shaped blocks, "
                     f"no blocks in the air, no blocks in the background. These {word} are "
                     f"the ONLY blocks in the picture. Do not pile them up or let them "
                     f"overlap; an uncountable heap is wrong.")

    emo = (plan.get("emotion_en") or plan.get("emotion_show_cn") or "").strip()
    if emo:
        parts.append(f"The face and body language must clearly show: {emo}.")
        if plan.get("no_smile"):
            # 参考图（原页）里孩子几乎都在笑，只写"嘴角向下"压不住笑容。
            # 这里必须点明「参考图的表情偏开心，要按文字重画」。
            parts.append("This is NOT a smiling scene. Repaint the face: mouth closed "
                         "and turned down, or open only for crying or shouting, never "
                         "for a smile; eyes do not curve into happy crescents; no teeth, "
                         "no grin. The expression in the reference image is happier than "
                         "this scene needs, so it must be repainted to match the "
                         "description above.")
        if plan.get("expression_override"):
            # 参考图和目标情绪冲突时（p007：原页难过、旧文案写成开心），
            # 必须明确告诉编辑模型"表情以文字为准"，否则它会优先保留参考图的脸。
            parts.append("This expression overrides the reference image: paint the eyebrows, "
                         "eyes and mouth exactly as described above, even if the reference "
                         "face shows a different expression. No smile unless it is asked for.")
        if plan.get("no_tears"):
            # "累得满头大汗"的页被画成流泪：汗珠和眼泪在这类画风里几乎同形，
            # 只要情绪词里有难过/累，模型就会加两道泪。这里写明"脸上是干的"。
            parts.append("Her face is dry: only small sweat drops on the forehead and "
                         "cheeks. There are NO tears in her eyes, no tear streaks on her "
                         "face, and she is not crying.")

    if count or action:
        parts.append("Every prop mentioned in the action above must be clearly visible "
                     "and correctly placed.")

    if plan.get("composition") == "split":
        # 分屏页最容易画成"两片空风景 + 角落里两个小人"，
        # 明确要求两边各自被人物占满，脸要看得到。
        parts.append("The frame is split into two halves: each half is filled by its own "
                     "character, both children large enough to see their faces clearly.")

    parts.append("One continuous scene filling the whole frame.")
    # 实测教训：第 7 页右镜头要"女孩蹲在草地上看虫子"，模型把她画成站在草坡顶端、
    # 脚下没有地面，整幅像悬空。人物与地面的接触关系要单独写死。
    parts.append("Characters are firmly grounded: standing, sitting or crouching on the "
                 "floor or grass, feet and body touching the ground, natural scale and "
                 "proportion. The main character is the clear subject and fills at least "
                 "one third of the frame width, with the room or meadow visible around them.")

    # avoid 是这一页的具体禁忌（"积木不要画成塔""小狗不要站立"）。
    # 之前只写在 planning 里没进 prompt，等于白算。
    avoid = (plan.get("avoid") or "").strip()
    if avoid:
        parts.append(f"必须避免：{avoid}。")

    if issues:
        parts.append("Fix these problems from the previous attempt: " + "; ".join(issues))
    return " ".join(parts)


def _img2img_prompt(page: PageData, plan: Dict, on_page: List[CharacterCard],
                    bible: Dict) -> str:
    """图生图重绘（KEYFRAME_MODE=img2img）用的中文短提示。

    这条路线的价值：底图就是原页对应的场景区域，画风、配色、笔触天然继承，
    不会出现"这一页扁平矢量、那一页水彩"；文字提示只负责改动作与表情。
    底图经过 strength 重绘（默认 0.65），成片像素是重新生成的，不是截图。
    """
    looks = []
    for c in on_page:
        info = vb.get(bible, c.name) or {}
        looks.append(info.get("appearance_cn") or c.identity_tokens)
    who = "；".join(l for l in looks if l) or "绘本主人公"
    scene = (plan.get("scene_en") or plan.get("scene_cn") or "").strip()
    action = (plan.get("action_en") or plan.get("action_cn") or "").strip()
    emo = (plan.get("emotion_en") or plan.get("emotion_show_cn") or "").strip()
    parts = ["儿童绘本插画，粗墨线勾边，淡彩水彩上色，纸张纹理明显，手绘质感。",
             f"画面里只有这一位角色：{who}。"]
    if scene:
        parts.append(f"场景：{scene}。")
    if action:
        parts.append(f"动作：{action}。")
    if emo:
        parts.append(f"表情与姿态：{emo}。")
    cnt, item = plan.get("count"), (plan.get("count_item") or "").strip()
    if cnt and item:
        parts.append(f"画面里能清楚数出 {int(cnt)} 个{item}。")
    parts.append("一张完整的单场景插画，铺满画幅，保持原图的人物长相与服装。")
    return "".join(parts)


def _scene_ref(page: PageData, out_dir: Path) -> Optional[str]:
    """取"参考图"：只裁出插画主体区域，不要整页版式。

    实测教训：直接把整页原图当参考，模型会把版式一起重画——第 2 页原页是
    「左边大图 + 右边三个小分格」，生成结果也是左边两个女孩、右边三团色块，
    既不是完整场景，也没法做动画。绘本的版式（文字区、分格）属于**排版**，
    不属于画面内容，必须裁掉。

    裁法：用 OCR 阶段得到的 image_regions（角色/物体框）求并集，外扩一圈。
    这样拿到的是"画着人和道具的那块画面"，通常就是主插图。
    """
    src = Path(page.image_path)
    edited = out_dir / "pages_edit" / src.name
    base = edited if edited.exists() else src
    try:
        cleaned = Path(text_erase.clean_if_page(str(base)))
    except Exception:
        cleaned = base

    regs = getattr(page, "image_regions", None) or []

    # 人工覆盖：VLM 的区域标注不可靠，自动裁法总有判断不了的版面。
    # 在 structured/ref_boxes.json 里按页号写 [x0, y0, x1, y1]（归一化）即可定点修正，
    # 优先级最高。格式：{"2": [0.0, 0.08, 0.5, 0.92], "4": [...]}
    override = out_dir / "structured" / "ref_boxes.json"
    if override.exists():
        try:
            cfg = json.loads(override.read_text(encoding="utf-8"))
            box = cfg.get(str(getattr(page, "page_no", "")))
            if box and len(box) >= 4:
                fixed = _region_ref(page, out_dir, [float(v) for v in box[:4]],
                                    f"p{page.page_no:03d}")
                if fixed:
                    return fixed
        except Exception as e:
            print(f"[imagegen] 第{getattr(page, 'page_no', '?')}页 ref_boxes 覆盖失败: {e}")
    blocks = []
    for r in regs:
        if not isinstance(r, dict):
            continue
        if str(r.get("region_type") or "") not in ("character", "scene", ""):
            continue
        b = r.get("bbox")
        if not b or len(b) < 4:
            continue
        try:
            x0, y0, a, c = (float(v) for v in b[:4])
        except (TypeError, ValueError):
            continue
        x1, y1 = (a, c) if (a >= x0 and c >= y0) else (x0 + a, y0 + c)
        if x1 - x0 <= 0.02 or y1 - y0 <= 0.02:
            continue
        blocks.append(([max(0.0, x0), max(0.0, y0), min(1.0, x1), min(1.0, y1)],
                       (x1 - x0) * (y1 - y0)))
    if not blocks:
        return str(cleaned)

    # 版面结构判定。VLM 的区域标注本身不可靠（第 3 页把同一个人标成 4 个分散的框，
    # 第 2 页把半个版面标成了角色），所以只用它推断"单幅 / 半幅主图 / 多格"：
    # - 有面积 ≥ 0.30 的大框：多半是"左（右）半幅主插图"，直接用它。
    #   并集会把右侧三个小分格一起并进来，重绘就变成分格内容（实测第 2 页翻车）；
    # - 3 个以上小框且横向铺开：多格教学页，取面积最大的一格，并扩到 16:9
    #   （实测第 3 页按并集裁会重绘出 5 个人物）；
    # - 其余：人物框并集。单幅插画页一直是这么裁的，稳定。
    big = [b for b, area in blocks if area >= 0.30]
    xs = [b[0] for b, _ in blocks] + [b[2] for b, _ in blocks]
    spread = max(xs) - min(xs)
    small_n = sum(1 for _, area in blocks if area < 0.20)
    if big:
        pick_box, expand = max(big, key=lambda b: (b[2] - b[0]) * (b[3] - b[1])), False
    elif len(blocks) >= 3 and small_n == len(blocks) and spread > 0.5:
        pick_box, expand = max(blocks, key=lambda t: t[1])[0], True
    else:
        pick_box, expand = None, False

    try:
        from PIL import Image
        with Image.open(cleaned) as im:
            im = im.convert("RGB")
            W, H = im.size
            if pick_box:
                x0, y0, x1, y1 = pick_box
                if expand:
                    # 单格扩到 16:9，带上周围背景，避免参考图只剩一个人物特写
                    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
                    w, h = x1 - x0, y1 - y0
                    target = (16 / 9) * (H / float(W))
                    if w / h < target:
                        w = h * target
                    else:
                        h = w / target
                    x0, x1 = max(0.0, cx - w / 2), min(1.0, cx + w / 2)
                    y0, y1 = max(0.0, cy - h / 2), min(1.0, cy + h / 2)
                pad = 0.0 if expand else 0.02
            else:
                x0 = min(b[0] for b, _ in blocks)
                y0 = min(b[1] for b, _ in blocks)
                x1 = max(b[2] for b, _ in blocks)
                y1 = max(b[3] for b, _ in blocks)
                pad = 0.03
            # 坐标是归一化值（0~1）；只外扩一点点：绘本页面底部常有出版社 logo/页码条，
            # 外扩太多会把它一起裁进来，模型会照着画一条奇怪的底栏。
            cx0, cy0 = max(0.0, x0 - pad), max(0.0, y0 - pad)
            cx1, cy1 = min(1.0, x1 + pad), min(0.96, y1 + pad)
            if (cx1 - cx0) > 0.92 and (cy1 - cy0) > 0.92:
                return str(cleaned)          # 人物几乎占满整页，不用裁
            crop = im.crop((int(cx0 * W), int(cy0 * H), int(cx1 * W), int(cy1 * H)))
            # 太小的裁片放大到 1000px 宽，避免输出糊
            if crop.width < 1000:
                ratio = 1000 / crop.width
                crop = crop.resize((1000, max(1, int(crop.height * ratio))), Image.LANCZOS)
            d = out_dir / "refs"
            d.mkdir(parents=True, exist_ok=True)
            dst = d / f"p{page.page_no:03d}_ref.png"
            crop.save(dst)
            return str(dst)
    except Exception as e:
        print(f"[imagegen] 第{getattr(page, 'page_no', '?')}页参考图裁剪失败，用整页: {e}")
        return str(cleaned)


def _region_ref(page: PageData, out_dir: Path, box: List[float],
                key: str = "") -> Optional[str]:
    """按给定的归一化区域裁参考图（拆镜头时用原页的「场景区域」）。

    为什么不用 `_scene_ref` 的并集裁法：第 7 页是左右两幅跨页图，
    两个角色的框并集几乎等于整页，裁出来人物只剩边角（实测生成出
    "贴墙站的陌生人"）。直接用 VLM 标好的 scene 区域，画面完整、画风同源。
    """
    src = Path(page.image_path)
    edited = out_dir / "pages_edit" / src.name
    base = edited if edited.exists() else src
    try:
        cleaned = Path(text_erase.clean_if_page(str(base)))
    except Exception:
        cleaned = base
    try:
        from PIL import Image
        with Image.open(cleaned) as im:
            im = im.convert("RGB")
            W, H = im.size
            vals = [max(0.0, min(1.0, float(v))) for v in box[:4]]
            x0, y0, x1, y1 = vals
            if x1 - x0 < 0.05 or y1 - y0 < 0.05:
                return str(cleaned)
            crop = im.crop((int(x0 * W), int(y0 * H), int(x1 * W), int(y1 * H)))
            if crop.width < 900:
                ratio = 900 / crop.width
                crop = crop.resize((900, max(1, int(crop.height * ratio))), Image.LANCZOS)
            d = out_dir / "refs"
            d.mkdir(parents=True, exist_ok=True)
            dst = d / f"{(key or f'p{page.page_no:03d}')}_ref.png"
            crop.save(dst)
            return str(dst)
    except Exception as e:
        print(f"[imagegen] 第{getattr(page, 'page_no', '?')}页场景参考裁剪失败，用整页: {e}")
        return str(cleaned)


def _ref_spec(page: PageData, plan: Dict, on_page: List[CharacterCard],
              bible: Dict) -> Dict:
    chars = []
    for c in on_page:
        info = vb.get(bible, c.name) or {}
        chars.append({"name": c.name,
                      "species_cn": info.get("species_cn") or "人类小孩",
                      "appearance_cn": info.get("appearance_cn") or ""})
    return {
        "characters": chars,
        "action_cn": plan.get("action_cn") or "",
        "count": plan.get("count"),
        "count_item": plan.get("count_item") or "",
        "emotion_cn": plan.get("emotion_show_cn") or "",
        "scene_cn": plan.get("scene_cn") or "",
    }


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
    # 重要：这里**不能写**"不要文字/不要分栏"这类否定句。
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
             out_dir: Path, prev_frame: Optional[Path] = None,
             plan_override: Optional[Dict] = None,
             key_prefix: Optional[str] = None,
             ref_side: Optional[str] = None,
             ref_box: Optional[List[float]] = None) -> Optional[Path]:
    """生成一页（或一个独立镜头）的关键帧。

    方案 3「分镜拆分」时传入：
    - plan_override：本镜头的单场景画面规划，绕过按页缓存的整页规划；
    - key_prefix：产物文件名前缀（如 p007a），避免两个镜头互相覆盖；
    - ref_side：left/right，只取原页对应半边作参考图，保证各镜头人物对得上。
    """
    mode = os.environ.get("KEYFRAME_MODE", "").strip().lower()
    prefix = (key_prefix or f"p{page.page_no:03d}").strip()

    # 原画直通模式（KEYFRAME_MODE=original）：把原页直接当关键帧，不做 AI 重绘。
    # 用于"分级读物"这类多宫格版式——一页里并排 4~6 个独立小场景，图生图会把它们
    # 揉成一张混乱的大图；原画本身是插画师作品，重绘只会掉质量。动效交给 videogen
    # 的 Ken Burns 推拉，画面保持原样。
    if mode == "original":
        page_dir = out_dir / "keyframes"
        page_dir.mkdir(parents=True, exist_ok=True)
        dst = page_dir / f"{prefix}_orig.png"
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

    # 视觉圣经 + 画面规划：两件都必须有，否则又回到"凭文字瞎猜"。
    bible = vb.build(out_dir, cards, [page])
    names = vb.resolve_characters(list(page.characters or []), bible)
    on_page = [c for c in cards if c.name in names]
    if not on_page:
        on_page = [c for c in cards if c.name in (page.characters or [])]
    plan = plan_override or build_visual_plan(out_dir, page, shot, bible, names)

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

    init_b64, init_strength, init_kind, palette = None, 0.0, "", ""
    if mode == "redraw":
        init_b64, init_strength, init_kind = None, 0.0, "无底图（纯文生图）"
    elif mode in ("ref", "img2img"):
        # 参考图 = 本页插画主体区域的裁片（文字已抹掉）。
        # ref：只提供人物长相与画风，模型"照着参考重画"；
        # img2img：把它当底图重绘（strength 默认 0.65），画风/配色直接继承。
        # 拆出来的独立镜头优先用原页「场景区域」作参考：完整包含本镜头的人物与
        # 背景，且两个镜头来自同一张原页，画风不会各走一边。
        if ref_box:
            ref_path = _region_ref(page, out_dir, ref_box, prefix)
        elif ref_side in ("left", "right"):
            ref_path = _half_ref(page, out_dir, ref_side)
        else:
            ref_path = _scene_ref(page, out_dir)
        init_b64 = _encode(str(ref_path))
        if mode == "img2img":
            init_strength = float(os.environ.get("IMG2IMG_STRENGTH", "0.65"))
            init_kind = f"图生图（{Path(ref_path).name}，强度 {init_strength}）"
        else:
            init_kind = f"参考图（{Path(ref_path).name}）"
    else:
        # 传统图生图：底图优先级 本页原图 > 上一页关键帧 > 角色裁片
        init_b64, init_strength, init_kind = _encode(str(page.image_path)), 0.55, "原页"
        if not init_b64 and prev_frame:
            init_b64, init_strength, init_kind = _encode(str(prev_frame)), 0.6, "上一页"
        if not init_b64 and ref_b64:
            init_b64, init_strength, init_kind = ref_b64, 0.5, "角色卡"
        palette = _palette_hint(str(page.image_path))

    # 候选模式（方案 2·人工挑图）每张只出一次、不自动验收重画：
    # 4 张候选本来就是要让人挑差异，自动验收反而把多样性筛没了，还烧钱。
    candidate = os.environ.get("PAGEPAL_CANDIDATE", "").strip().lower() in ("1", "true", "yes")
    # ref 模式一次出图约 70s，验收 + 重画成本高；给 3 次机会（含首次）。
    if mode in ("ref", "img2img"):
        # 候选模式也要给一次重试：429 是分钟级限流，退避后往往就过了。
        # 只给 1 次会让绝大多数候选在限流时直接掉进兜底文生图，产物不可用。
        attempts = 2 if candidate else max(3, int(os.environ.get("KEYFRAME_ATTEMPTS", "3")))
    elif mode == "redraw":
        # 整本连续出图很容易撞每分钟请求数上限（429 IPM limit），多给几次
        attempts = max(config.image_max_retry + 1, 6)
    else:
        attempts = config.image_max_retry + 1

    spec = _ref_spec(page, plan, on_page, bible) if mode in ("ref", "img2img") else None
    issues: List[str] = []
    best_frame, best_score, last_check = None, -1.0, {}

    # 分屏页（两个人物在两个地点）：左右各画一次再拼，避免模型只画一个人。
    if mode in ("ref", "img2img") and spec is not None and plan.get("composition") == "split":
        sp = _generate_split(gen, page, plan, on_page, bible, spec, page_dir, prefix)
        if sp:
            return sp
        print(f"[imagegen] 第{page.page_no}页分屏生成失败，改走整页重绘")

    for attempt in range(attempts):
        params = {
            "story_text": shot.get("narration", ""),
            "story_title": f"第{page.page_no}页：{shot.get('event', '')}",
            "main_role": "、".join(c.name for c in on_page) or "原绘本角色",
            "scene": page.scene,
            "paragraph_index": page.page_no,
            "session_dir": str(out_dir),
            "prev_image_base64": None if mode in ("ref", "redraw") else init_b64,
            "strength": init_strength,
            "palette_hint": palette,
            "style_prompt": (bible.get("style_en") if mode == "ref" else
                             (on_page[0].style_prompt if on_page else "温馨水彩绘本画风")),
            "role_hint": style_hint,
        }
        if mode == "ref":
            params["edit_image_b64"] = init_b64
            params["raw_prompt"] = _ref_prompt(page, plan, on_page, bible, issues)
            params["negative_prompt"] = _neg_for(plan, on_page)
            params["image_size"] = "1280x720"
        elif mode == "img2img":
            params["raw_prompt"] = _img2img_prompt(page, plan, on_page, bible)
            params["negative_prompt"] = _neg_for(plan, on_page)
            params["image_size"] = "1280x720"
        elif mode == "redraw":
            params["raw_prompt"] = _redraw_prompt(page, shot, on_page, palette)
            params["negative_prompt"] = _neg_for(plan, on_page)
            # 成片是 1280x720。出方图再塞进 16:9 画布，两侧只能靠模糊背景填，
            # 画面主体缩成中间一条，很难看。
            params["image_size"] = "1280x720"
        try:
            result = gen.call(params)
            if not result.get("success"):
                # 429 限流：退避再试，别在限流窗口里连续撞
                time.sleep(8 + attempt * 10)   # IPM 限流窗口较长，退避要够
                continue
        except Exception as e:
            hint = str(e)
            if "429" in hint or "rate" in hint.lower() or "限流" in hint:
                time.sleep(8 + attempt * 10)   # IPM 限流窗口较长，退避要够
            continue

        frame = Path(result["image_paths"][0])
        frame = _rename(frame, page_dir / f"{prefix}_a{attempt}.png")

        if candidate:
            # 候选版直接落盘，由人工目检决定用哪一张
            return _finalize(frame, page_dir, prefix)

        if mode in ("ref", "img2img"):
            check = frame_check.verify(frame, spec)
            last_check = check
            (page_dir / f"{prefix}_check.json").write_text(
                json.dumps({"attempt": attempt, **check}, ensure_ascii=False, indent=1),
                encoding="utf-8")
            if check["pass"]:
                print(f"[imagegen] 第{page.page_no}页通过验收（第{attempt + 1}次，{init_kind}）")
                return _finalize(frame, page_dir, prefix)
            issues = check["issues"][:4]
            hard = check.get("hard_fail") or []
            print(f"[imagegen] 第{page.page_no}页未通过"
                  f"（{'硬性：' + ','.join(hard) if hard else '细节'}）："
                  f"{'；'.join(issues)[:120]}")
            if not hard and attempt >= 1:
                # 只剩动作/数量/情绪这类细节差异：模型再画一次也未必更好，
                # 收下这一版并留痕，避免整本卡在单页上烧钱。
                print(f"[imagegen] 第{page.page_no}页细节未完全达标，收下当前版本")
                return _finalize(frame, page_dir, prefix)
            best_frame = frame
            continue

        # 旧模式：一致性自检（VL 对比角色卡）
        score = 1.0
        if on_page:
            try:
                from backend.agents.understanding.vlm_agent import check_style_consistency
                score = check_style_consistency(frame, on_page[0])
            except Exception:
                score = 1.0  # 自检不可用时不阻塞主链路
        if score >= 0.75:
            return _finalize(frame, page_dir, prefix)
        if score > best_score:
            best_frame, best_score = frame, score

    # 参考图路线彻底失败（人物比例失控 / 主体缩在角落 / 人数一直不对）时，
    # 换一条生成路径试试——纯文生图对这种失败模式往往一次就过。
    # 候选池里宁可少一张，也不要一张人物长相跑偏的兜底图——人工挑图时它会被
    # 误当成"画风不同但也许能用"，反而拖慢判断。所以候选模式不走兜底。
    if mode in ("ref", "img2img") and not candidate and (best_frame is None or last_check.get("hard_fail")):
        fb = _t2i_fallback(gen, page, plan, on_page, bible, spec, page_dir, prefix)
        if fb:
            return fb

    if best_frame is not None:
        # 没通过验收也留最好的一版，但在日志里写清楚问题，方便事后定位。
        if last_check and not last_check.get("pass"):
            print(f"[imagegen] 第{page.page_no}页用最接近的一版（未完全通过验收）")
        return _finalize(best_frame, page_dir, prefix)
    if mode in ("redraw", "ref", "img2img"):
        # 关键：重绘失败**不能**退回原页插图——那会把插画像素混进成片，
        # 正是用户明确禁止的"从插画上截图做动画"。返回 None 让上层跳过该页。
        print(f"[imagegen] 第{page.page_no}页重绘失败（不回落原画）")
        return None
    # 彻底降级：用原页图当关键帧（配 Ken Burns 动效，仍是"动起来"的）
    return Path(page.image_path)


def _t2i_fallback(gen, page: PageData, plan: Dict, on_page: List[CharacterCard],
                  bible: Dict, spec: Dict, page_dir: Path, prefix: str = "",
                  attempts: int = 2) -> Optional[Path]:
    """参考图重绘连续失败时的兜底：改走文生图。

    编辑模型有个坏习惯——参考图里人物大、道具少时，它会把人物放大成"巨人特写"，
    或者把主体缩到角落、画面大半是花草。这种失败模式换多少次种子都一样，
    换一条生成路径（纯文生图）反而经常一次就对。画风由 bible 的同一条风格串
    保证，所以兜底不会破坏整本的一致性。
    """
    style = (bible or {}).get("style_en") or ("children's picture book watercolour, "
                                              "soft warm palette, paper texture")
    chars = "；".join(
        f"{c.name}: " + ((vb.get(bible, c.name) or {}).get("appearance_en") or c.identity_tokens)
        for c in on_page)
    action = (plan.get("action_en") or plan.get("action_cn") or "").strip()
    scene = (plan.get("scene_en") or plan.get("scene_cn") or "").strip()
    count = plan.get("count")
    item = _ITEM_EN.get((plan.get("count_item") or "").strip(), (plan.get("count_item") or "").strip())
    emo = (plan.get("emotion_en") or "").strip()

    prompt = (f"{style}. Children's picture-book illustration, 16:9 landscape, "
              "full body visible, normal child proportions (head about one quarter of body height). "
              f"{'Characters: ' + chars + '. ' if chars else ''}"
              f"{'Setting: ' + scene + '. ' if scene else ''}"
              f"{'Action: ' + action + ' ' if action else ''}"
              f"{('Exactly ' + str(int(count)) + ' ' + item + ' are visible. ') if count and item else ''}"
              f"{'Expressions: ' + emo + '. ' if emo else ''}"
              "One continuous scene filling the whole frame.")

    for i in range(attempts):
        try:
            res = gen.call({
                "raw_prompt": prompt,
                "negative_prompt": _neg_for(plan, on_page),
                "image_size": "1280x720",
                "palette_hint": "",
                "style_prompt": style,
                "session_dir": str(page_dir.parent),
                "paragraph_index": page.page_no,
            })
            if not res.get("success"):
                time.sleep(4 + i * 5)
                continue
        except Exception as e:
            print(f"[imagegen] 第{page.page_no}页兜底生图异常: {e}")
            continue
        frame = _rename(Path(res["image_paths"][0]),
                        page_dir / f"{prefix}_fb{i}.png")
        check = frame_check.verify(frame, spec)
        (page_dir / f"{prefix}_check_fb{i}.json").write_text(
            json.dumps({"attempt": f"t2i-{i}", **check}, ensure_ascii=False, indent=1),
            encoding="utf-8")
        if check["pass"] or not check.get("hard_fail"):
            print(f"[imagegen] 第{page.page_no}页兜底文生图通过（第{i + 1}次）")
            # 兜底产物不带参考图，人物长相/画风大概率跑偏（实测 p007b 出过红发陌生人）。
            # 文件名带 _fb，pick_frames 据此直接判失败，不让它混进候选。
            return _finalize(frame, page_dir, f"{prefix}_fb")
    return None


def _half_ref(page: PageData, out_dir: Path, side: str) -> Optional[str]:
    """把原页裁成左/右半边，供分屏页分别生成。"""
    full = _scene_ref(page, out_dir)
    try:
        from PIL import Image
        with Image.open(full) as im:
            im = im.convert("RGB")
            W, H = im.size
            box = (0, 0, W // 2 + int(W * 0.04), H) if side == "left" else \
                  (W // 2 - int(W * 0.04), 0, W, H)
            crop = im.crop(box)
            d = out_dir / "refs"
            d.mkdir(parents=True, exist_ok=True)
            dst = d / f"p{page.page_no:03d}_{side}.png"
            crop.save(dst)
            return str(dst)
    except Exception as e:
        print(f"[imagegen] 分屏参考图裁剪失败: {e}")
        return full


def _compose_halves(left: Path, right: Path, dst: Path) -> Optional[Path]:
    """左右两张各自生成的图拼成一张 16:9。"""
    try:
        from PIL import Image
        with Image.open(left) as a, Image.open(right) as b:
            h = 720
            a = a.convert("RGB").resize((h, h) if a.width / a.height > 1 else
                                        (int(h * a.width / a.height), h), Image.LANCZOS)
            b = b.convert("RGB").resize((h, h) if b.width / b.height > 1 else
                                        (int(h * b.width / b.height), h), Image.LANCZOS)
            a = a.resize((640, 720), Image.LANCZOS)
            b = b.resize((640, 720), Image.LANCZOS)
            canvas = Image.new("RGB", (1280, 720), (255, 255, 255))
            canvas.paste(a, (0, 0))
            canvas.paste(b, (640, 0))
            canvas.save(dst)
            return dst
    except Exception as e:
        print(f"[imagegen] 分屏拼合失败: {e}")
        return None


def _generate_split(gen, page: PageData, plan: Dict, on_page: List[CharacterCard],
                    bible: Dict, spec: Dict, page_dir: Path,
                    prefix: str = "") -> Optional[Path]:
    """分屏页：左右各画一张再拼起来。

    为什么不让模型一次画完：这一页是「花花在家、小满在草地」，
    给一张参考图时模型总会丢掉其中一个人（实测连续三次都只剩一个孩子，
    另一半画成空草地）。拆成两次生成，每半边只有一个人一个场景，稳定得多，
    最后按 640+640 拼成 1280x720，视觉上仍是同一张跨页插画。
    """
    left_text = (plan.get("split_left_cn") or "").strip()
    right_text = (plan.get("split_right_cn") or "").strip()
    names = [c.name for c in on_page]
    left_chars = [c for c in on_page if c.name and c.name in left_text] or on_page[:1]
    right_chars = [c for c in on_page if c not in left_chars] or on_page[1:]

    outs = []
    for side, chars, text in (("left", left_chars, left_text),
                              ("right", right_chars, right_text)):
        if not chars:
            return None
        ref = _half_ref(page, page_dir.parent, side)
        if not ref or not _encode(str(ref)):
            return None
        sub_plan = {
            "composition": "single",
            "scene_en": text or plan.get("scene_en") or "",
            "scene_cn": text or plan.get("scene_cn") or "",
            "action_en": (f"{chars[0].name} " + (text.split(chars[0].name, 1)[-1]
                                                 if chars[0].name in text else text)),
            "action_cn": text,
            "emotion_en": plan.get("emotion_en") or "",
            "emotion_show_cn": plan.get("emotion_show_cn") or "",
            "count": None, "count_item": "",
        }
        prompt = _ref_prompt(page, sub_plan, chars, bible)
        prompt += " This is one half of a two-panel spread; fill the frame with this one scene."
        res = gen.call({"edit_image_b64": _encode(str(ref)), "raw_prompt": prompt,
                        "negative_prompt": _neg_for(sub_plan, chars), "image_size": "1280x720",
                        "session_dir": str(page_dir), "paragraph_index": page.page_no})
        if not res.get("success"):
            return None
        outs.append(Path(res["image_paths"][0]))

    dst = page_dir / f"{prefix}_split.png"
    merged = _compose_halves(outs[0], outs[1], dst)
    if not merged:
        return None
    check = frame_check.verify(merged, spec)
    (page_dir / f"{prefix}_check_split.json").write_text(
        json.dumps({"attempt": "split", **check}, ensure_ascii=False, indent=1),
        encoding="utf-8")
    print(f"[imagegen] 第{page.page_no}页分屏拼合完成"
          f"（{'通过验收' if check['pass'] else '仍有问题：' + '；'.join(check['issues'])[:80]}）")
    return _finalize(merged, page_dir, prefix)


def _finalize(frame: Path, page_dir: Path, prefix: str) -> Path:
    """把选中版本固定成 pNNN_redraw.png，供成片与字幕/时间轴引用。"""
    dst = page_dir / f"{prefix}_redraw.png"
    try:
        shutil.copyfile(frame, dst)
        return dst
    except Exception:
        return frame


def _rename(src: Path, dst: Path) -> Path:
    try:
        return src.replace(dst)
    except Exception:
        return src
