"""视觉圣经：把原绘本的「人物长什么样 + 整本书什么画风」整理成可复用约束。

真实踩过的坑（同一本书）：
- 页与页之间画风不统一，同一个角色换个发型、换张脸；
- 角色卡的外观是**照着名字猜的**：小狗的名字叫「黄米团」，卡片就写成
  "round fluffy yellow glutinous rice ball"，生成时真的画出一个黄色饭团；
- 只给文字提示，模型没有任何人物长相可依据，只能自由发挥。

解决思路：
1. 以**原绘本的角色裁片**为唯一事实来源，由 VL 模型判定物种/性别/外形，
   名字只当标签，不参与外观推断（名字叫「黄米团」也必须画成小狗）；
2. 书级画风只保留**一条**，不再让每个角色卡各自带一套 style_prompt；
3. 生成关键帧时以本页原图作参考图，人物长相与画风直接从图里继承。

产物：`<book_dir>/visual_bible.json`，可人工编辑，后续生成一律读它。
"""

import json
import re
from pathlib import Path
from typing import Dict, List, Optional

from backend import config
from backend.schemas import CharacterCard

_analyzer = None

# 占位/泛称角色名：无字绘本里同一个孩子会被逐页叫成不同名字。
GENERIC_NAMES = {
    "小女孩", "小男孩", "女孩", "男孩", "小孩", "小人儿", "小朋友", "孩子",
    "小妹妹", "小哥哥", "小姐姐", "小弟弟", "主人公", "主角",
}

_SPECIES_EN = {
    "人类": "human child", "人": "human child",
    "狗": "small dog", "小狗": "small dog", "猫": "cat", "小猫": "cat",
    "兔": "rabbit", "兔子": "rabbit", "熊": "bear", "小熊": "bear",
    "鸟": "bird", "小鸟": "bird", "鸭": "duck", "鸭子": "duck",
    "猪": "pig", "小猪": "pig", "鼠": "mouse", "老鼠": "mouse",
    "刺猬": "hedgehog", "狐": "fox", "狐狸": "fox", "羊": "sheep",
}

# 角色名里直接写着物种的（"小狗""小兔子"）——这种名字比裁片更可靠：
# 裁片可能是自动裁的，会裁到旁边的人；名字里写了"狗"就一定是狗。
_NAME_SPECIES = (("狗", "small dog", "小狗"), ("猫", "cat", "小猫"),
                 ("兔", "rabbit", "兔子"), ("熊", "bear", "小熊"),
                 ("鸟", "bird", "小鸟"), ("鸭", "duck", "鸭子"),
                 ("猪", "pig", "小猪"), ("鼠", "mouse", "老鼠"),
                 ("狐", "fox", "狐狸"), ("刺猬", "hedgehog", "刺猬"),
                 ("羊", "sheep", "小羊"))


def _species_from_name(name: str):
    for cn, en, label in _NAME_SPECIES:
        if cn in (name or ""):
            return en, label
    return None, None


def _get_analyzer():
    global _analyzer
    if _analyzer is None:
        from backend.services.vlm_client import ImageObjectAnalyzer
        _analyzer = ImageObjectAnalyzer(config.image_analysis_url,
                                        config.image_api_key,
                                        config.image_model)
    return _analyzer


def _ask(image_path: str, prompt: str) -> Optional[Dict]:
    """问 VL 模型一个结构化问题，返回 dict；失败返回 None（不阻塞主链路）。"""
    try:
        raw = _get_analyzer()._call_non_stream({"image_path": str(image_path),
                                                "prompt": prompt})
    except Exception as e:
        print(f"[visual_bible] 视觉分析失败: {e}")
        return None
    if not isinstance(raw, dict) or raw.get("error"):
        return None
    return raw


def _probe_character(card: CharacterCard) -> Dict:
    """看角色裁片，判定它到底是什么生物/东西，以及长什么样。

    关键：**不许根据名字推断长相**。裁片里是狗就写狗，哪怕角色名叫「黄米团」。
    但名字里直接带物种词的（"小狗""小兔子"）反过来更可靠——裁片是自动裁的，
    可能裁到旁边的人，这时以名字为准，并换一张裁片再确认。
    """
    refs = [p for p in (card.ref_images or []) if Path(p).exists()]
    if not refs:
        return {}
    expected, expected_label = _species_from_name(card.name)
    focus = ""
    if expected_label:
        # 裁片里常常人和动物同时入镜（"小狗"那张裁到了趴着的小女孩），
        # 不限定主体就会把人的发型衣服当成狗的外形。
        focus = (f"注意：画面里如果有多个主体，只描述其中的{expected_label}，"
                 f"不要描述其他人物。")
    prompt = (
        "只看这张图，不要根据任何名字猜测。图中主体是什么？只输出 JSON：\n"
        f"{focus}\n"
        '{"species":"human|dog|cat|rabbit|bear|bird|duck|pig|mouse|fox|object|other",'
        '"species_cn":"中文物种，如 人类小孩 / 小狗 / 小猫 / 兔子 / 物体",'
        '"gender":"女|男|不适用",'
        '"age_cn":"如 5岁女孩 / 成年 / 幼犬",'
        '"appearance_cn":"一句话中文外形：发型发色、脸型、衣服颜色款式、显著特征；'
        '若是动物则写毛色、耳朵、体型、尾巴",'
        '"appearance_en":"concise English appearance: hair, face, clothing colors, distinctive marks",'
        '"is_food":"true|false，它看起来像食物吗"}'
    )
    best = None
    for ref in refs[:3]:
        data = _ask(ref, prompt) or {}
        sp = str(data.get("species") or "").strip().lower()
        if not sp or sp == "other":
            cn = str(data.get("species_cn") or "")
            sp = next((v for k, v in _SPECIES_EN.items() if k in cn), "")
        if best is None:
            best = (data, ref, sp)
        if expected and sp == expected:
            best = (data, ref, sp)
            break          # 找到了与名字相符的裁片，不用再试
    data, used_ref, species = best if best else ({}, refs[0], "")
    species_cn = str(data.get("species_cn") or "").strip()
    if expected:
        # 名字写了物种就以名字为准（自动裁片经常裁偏）
        species, species_cn = expected, expected_label
    return {
        "name": card.name,
        "species": species or "human",
        "species_cn": species_cn or "人类小孩",
        "gender": str(data.get("gender") or "").strip(),
        "age_cn": str(data.get("age_cn") or "").strip(),
        "appearance_cn": str(data.get("appearance_cn") or "").strip(),
        "appearance_en": str(data.get("appearance_en") or "").strip(),
        "ref_images": ([used_ref] + [p for p in refs if p != used_ref])[:3],
        "first_seen_page": card.first_seen_page,
    }


def _probe_style(page_image: str) -> str:
    prompt = (
        "这是一本儿童绘本的内页。用一段英文描述它的绘画风格与配色，"
        "要能作为画风提示词复用（例如 medium、纸纹、线条、上色方式、色调、光线）。"
        '只输出 JSON：{"style_en":"...","palette_cn":"..."}'
    )
    data = _ask(page_image, prompt) or {}
    return str(data.get("style_en") or "").strip()


def _content_page(pages) -> Optional[str]:
    for p in sorted(pages, key=lambda x: getattr(x, "page_no", 0)):
        # 跳过封面：封面常是纯文字排版，画风参考价值低
        if getattr(p, "page_no", 1) <= 1:
            continue
        path = getattr(p, "image_path", "")
        if path and Path(path).exists():
            return path
    return None


def build(book_dir: Path, cards: List[CharacterCard], pages,
          force: bool = False) -> Dict:
    """生成/读取视觉圣经。已存在且非 force 时直接复用（避免每页都重复问模型）。"""
    path = Path(book_dir) / "visual_bible.json"
    if path.exists() and not force:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if data.get("characters"):
                return data
        except Exception:
            pass

    print(f"[visual_bible] 构建视觉圣经（{len(cards)} 个角色）…")
    chars = []
    if cards:
        # 同一页的多张裁片可能来自同一角色：按名字去重，保留参考图最多的那张卡
        by_name: Dict[str, CharacterCard] = {}
        for c in cards:
            old = by_name.get(c.name)
            if old is None or len(c.ref_images or []) > len(old.ref_images or []):
                by_name[c.name] = c
        for c in by_name.values():
            info = _probe_character(c)
            if not info:
                info = {
                    "name": c.name, "species": "human", "species_cn": "人类小孩",
                    "gender": "", "age_cn": "",
                    "appearance_cn": c.identity_tokens,
                    "appearance_en": c.identity_tokens,
                    "ref_images": list(c.ref_images or [])[:3],
                    "first_seen_page": c.first_seen_page,
                }
            info["voice"] = c.voice_id
            chars.append(info)
            print(f"  {info['name']:<6} → {info['species_cn']:<8} "
                  f"{(info['appearance_cn'] or '')[:36]}")

    # 每个角色在多少页里被提到：用来判断谁是主角，也用来把"小女孩/小妹妹"
    # 这类泛称还原成正式角色名（出场最多的两个人就是主角）。
    counts: Dict[str, int] = {}
    for p in pages or []:
        for n in (getattr(p, "characters", None) or []):
            counts[n] = counts.get(n, 0) + 1
    for c in chars:
        c["pages_with"] = counts.get(c["name"], 0)

    style = ""
    ref_page = _content_page(pages)
    if ref_page:
        style = _probe_style(ref_page)
    if not style:
        # 兜底：用第一张角色卡的风格描述（老数据里这条一般就是水彩绘本风）
        style = (cards[0].style_prompt if cards else
                 "children's picture-book watercolor illustration, soft warm palette, "
                 "visible paper texture, gentle rounded shapes")

    data = {
        "book_id": Path(book_dir).name,
        "style_en": style,
        "style_ref_page": ref_page or "",
        "characters": chars,
    }
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[visual_bible] 已写入 {path}")
    return data


def get(data: Dict, name: str) -> Optional[Dict]:
    for c in data.get("characters", []):
        if c.get("name") == name:
            return c
    return None


def is_human(info: Optional[Dict]) -> bool:
    return bool(info) and info.get("species") in ("human", "人")


def resolve_characters(page_names: List[str], data: Dict) -> List[str]:
    """把页面上的角色名对齐到视觉圣经。

    处理两类脏数据：
    1. 泛称（小女孩/小妹妹）：低幼绘本里同一个孩子会被逐页叫成不同名字。
       本页出现几个泛称，就按「出场页数」把全书主要人类角色依次填进去——
       《一起搭积木吧》第 5 页的「小女孩+小妹妹」因此还原成「小满+花花」，
       否则每次都被当成两个新人物，脸自然对不上。
    2. 名字不在角色表里：保留原名（可能是道具或拟人化角色）。
    """
    known = {c["name"]: c for c in data.get("characters", [])}
    # 主角排序：出场页数多的优先，同票按首次出场页
    humans = [c["name"] for c in sorted(
        (c for c in data.get("characters", []) if is_human(c)),
        key=lambda c: (-int(c.get("pages_with") or 0), c.get("first_seen_page") or 99))]
    out, used = [], set()
    for n in page_names:
        if n in GENERIC_NAMES and humans:
            pick = next((h for h in humans if h not in used), humans[0])
            out.append(pick)
            used.add(pick)
        else:
            out.append(n)
            if n in known:
                used.add(n)
    # 去掉重复（同一页里两个泛称换成同一个人的情况）
    seen, dedup = set(), []
    for n in out:
        if n in seen and n in humans:
            continue
        seen.add(n)
        dedup.append(n)
    return dedup


_CN_NUM = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6,
           "七": 7, "八": 8, "九": 9, "十": 10}


def count_hint(text: str) -> Optional[int]:
    """从文本里抽出「要明确画出来」的数量。

    低幼绘本的数字感知页会写成「三块、四块、五块」——要画的是**最后那个**
    （也就是当前这一页的进度），不是所有数字。
    """
    if not text:
        return None
    nums = []
    for m in re.finditer(r"([一二两三四五六七八九十]|\d{1,2})\s*(?:块|个|只|颗|片|根|朵|张)", text):
        tok = m.group(1)
        n = int(tok) if tok.isdigit() else _CN_NUM.get(tok)
        if n and 1 <= n <= 20:
            nums.append(n)
    return max(nums) if nums else None
