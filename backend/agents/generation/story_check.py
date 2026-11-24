"""画面故事逻辑检验（Story Logic Check）。

为什么单独一个模块
------------------
画质验收（`imagegen.frame_check`、`scripts/score_candidates`）只看「像不像这本
绘本」——画风、有没有文字、是不是单场景。它抓不到下面这些**故事逻辑错误**，
而这三类恰恰是用户反复指出的：

1. 数字对不上："三块、四块、五块" 的塔画了九块；"六块…九块" 的塔只画了六块。
   这是数学启蒙绘本的核心信息，画错等于教错。
2. 表情/动作不对：该累得流汗的被画成流泪，该生气、该难过的被画成微笑，
   单人页莫名多出一个人。
3. 配音串页：第 8 页（生日）的旁白里混进了第 7 页的"看小虫子"。

做法：把每页**文字**抽成结构化事实（谁出场、几个人、什么表情、可数道具几个、
禁止项），再用 VLM / ASR 逐项核对产物，最后产出一份可读报告。硬错误（人数、
数量、表情冲突、配音串页）直接返回给重生成流程，软错误（构图、道具位置）只记录。

命令行
------
    ./.venv/Scripts/python.exe -m scripts.check_story --book book_e317cdf3
    ./.venv/Scripts/python.exe -m scripts.check_story --book book_e317cdf3 --pages 2,3,8
    ./.venv/Scripts/python.exe -m scripts.check_story --book book_e317cdf3 --no-audio
"""

from __future__ import annotations

import json
import re
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

from backend import config

# ---------------------------------------------------------------- 文字 → 事实

_CN_DIGIT = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
             "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}

_COUNT_RE = re.compile(r"([一二两三四五六七八九十]|\d+)\s*(块|个|只|片|张|朵|颗|把|本)")

_ITEM_CN = {"块": "积木块", "个": "个", "只": "只", "片": "片", "张": "张",
            "朵": "朵", "颗": "颗", "把": "把", "本": "本"}

_EMO_RULES = (
    ("crying", ("号啕", "大哭", "哭", "眼泪", "sob", "cry", "tear")),
    ("angry", ("生气", "愤怒", "怒", "吵架", "angry", "anger", "frown", "glare")),
    ("sad", ("难过", "伤心", "孤单", "委屈", "低落", "sad", "upset", "lonely")),
    ("strained", ("用力", "累", "汗", "咬牙", "专注", "strained", "sweat")),
    ("happy", ("开心", "高兴", "笑", "惊喜", "happy", "smile", "joy")),
)

_FORBID_PATTERNS = (
    ("no_extra_person", ("不能出现第二个人", "只能有", "不要出现第三个", "多出来的人")),
    ("no_smile", ("不要画成笑脸", "不是微笑", "不许笑", "不要笑")),
    ("no_tears", ("不要哭", "不要流泪", "不哭")),
    ("no_text", ("文字", "乱码", "字幕")),
)

# 这本书里的"角色"不都是人：黄米团是一只小狗。旧逻辑把 on_screen 全部当成
# 人头去数，于是每页只要出现狗就报"人数 2 ≠ 应为 3"，把真错误淹了。
# 现在按 species 拆开核：人类小孩数 + 动物只数，各算各的。
_PET_HINT = ("狗", "猫", "兔", "鸟", "熊", "鸭", "小鸡", "黄米团", "宠物",
             "dog", "puppy", "cat", "kitten", "rabbit", "bird", "bear", "duck")


def _is_pet(name: str, species: Dict[str, str]) -> bool:
    sp = (species.get(name) or "").lower()
    if sp:
        return sp not in ("human", "person", "人类", "人类小孩", "小孩")
    return any(k in (name or "") for k in _PET_HINT)


def _species_map(book: Dict) -> Dict[str, str]:
    out = {}
    chars = (book.get("bible") or {}).get("characters") or []
    for c in chars if isinstance(chars, list) else []:
        n = str(c.get("name") or "")
        if n:
            out[n] = str(c.get("species") or "")
    return out


def _num(tok: str) -> Optional[int]:
    if tok.isdigit():
        return int(tok)
    if tok in _CN_DIGIT:
        return _CN_DIGIT[tok]
    if tok.startswith("十"):
        return 10 + _CN_DIGIT.get(tok[1:], 0)
    return None


def numbers_in(text: str) -> List[int]:
    out = []
    for m in _COUNT_RE.finditer(text or ""):
        n = _num(m.group(1))
        if n is not None:
            out.append(n)
    return out


def _emotion_of(*texts: str) -> str:
    blob = " ".join(t for t in texts if t).lower()
    # 否定句会被误判：第 3 页提示词里写着 "No tears, no crying face, not smiling"，
    # 旧逻辑看到 "cry" 就判成 crying，把"只流汗"的合格图当成了哭。
    # 先把否定短语整段抹掉，再匹配正向情绪词。
    blob = re.sub(r"\b(?:no|not|never|without)\s+(?:tears?|crying|sob\w*|smil\w*)\b",
                  " ", blob)
    for w in ("没有眼泪", "不是哭", "不要哭", "不哭", "没有哭", "不是微笑",
              "不要画成笑脸", "不许笑", "没有笑容"):
        blob = blob.replace(w, " ")
    for name, keys in _EMO_RULES:
        if any(k in blob for k in keys):
            return name
    return "neutral"


def _forbid(text: str) -> Dict[str, bool]:
    blob = text or ""
    return {name: any(k in blob for k in keys) for name, keys in _FORBID_PATTERNS}


def load_json(path: Path) -> Dict:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return {}


def load_book(book: str) -> Dict:
    """读出这一本书的页面、画面规划、分镜表、旁白。"""
    root = Path(config.OUTPUT_DIR) / book
    out = Path(config.OUTPUT_DIR) / f"{book}_redraw"
    if not (out / "structured").exists():
        out = root
    pages = {}
    for p in sorted((root / "structured").glob("page_*.json")):
        d = load_json(p)
        no = int(d.get("page_no") or 0)
        if no:
            pages[str(no)] = d
    caps = {}
    segs = load_json(root / "structured" / "segments.json")
    for s in (segs if isinstance(segs, list) else segs.get("segments", [])):
        try:
            caps[str(int(s.get("page_no")))] = s.get("caption") or ""
        except (TypeError, ValueError):
            continue
    return {"root": root, "out": out, "pages": pages,
            "plans": load_json(out / "structured" / "visual_plan.json"),
            "shots": load_json(out / "structured" / "shot_plan.json"),
            "bible": load_json(out / "visual_bible.json") or load_json(out / "bible.json"),
            "captions": caps}


def facts_for(book: Dict, key: str) -> Dict:
    """把一页/一个镜头抽成可核对的事实。key 可以是 "3" 或 "p003b"。"""
    m = re.match(r"p?(\d+)", str(key))
    no = str(int(m.group(1))) if m else str(key)
    side = str(key)[4:] if len(str(key)) > 4 and str(key).startswith("p") else ""
    page = book["pages"].get(no) or {}
    plan = book["plans"].get(no) or {}

    names = list(page.get("characters") or [])
    # 页级 characters 是"这一页出现过的人"，不等于"这一帧要画几个人"：
    # 第 8 页 story 提到小满，但画面只有花花一个人在窗边。视觉规划里的
    # on_screen / on_screen_count 才是构图的准绳。
    on_screen = list(plan.get("on_screen") or [])
    on_screen_count = plan.get("on_screen_count")
    action_cn = plan.get("action_cn") or ""
    emo_src = [plan.get("emotion_cn") or "", plan.get("emotion_show_cn") or "",
               plan.get("emotion_en") or "", page.get("emotion") or ""]
    count, item = plan.get("count"), plan.get("count_item") or ""

    if side in ("a", "b"):
        s = "left" if side == "a" else "right"
        action_cn = plan.get(f"split_{s}_cn") or action_cn
        count, item = None, ""
        emo_src = [plan.get(f"split_{s}_emotion_en") or "", plan.get("avoid") or ""]
        for sh in (book["shots"].get(no) or {}).get("shots") or []:
            if sh.get("clip_key") == str(key) and sh.get("characters"):
                names = list(sh["characters"])
                action_cn = sh.get("action_cn") or action_cn
                emo_src = [sh.get("emotion_en") or ""] + emo_src
                break

    text = (page.get("ocr_text") or "").replace("\n", " ")
    caption = book["captions"].get(no) or ""
    nums = numbers_in(text) or numbers_in(caption)
    # 只有视觉规划里**明确要求数量**的页才核对数字。否则会把叙事里的
    # "一个人，不好玩"（第 7 页）当成"画面必须有 1 个某物"，误报一堆。
    wants_count = plan.get("count") is not None or bool(plan.get("count_layout"))
    text_count = max(nums) if (nums and wants_count) else None

    forbid = _forbid(" ".join([plan.get("avoid") or "", action_cn,
                               plan.get("emotion_en") or ""]))
    emotion = _emotion_of(*emo_src, action_cn)
    if forbid.get("no_smile") and emotion == "happy":
        emotion = "strained"

    # 拆分镜头（p009b 是"黄米团叼卡片飞奔"）的出场角色以分镜表为准：
    # 用页级 on_screen 会把 p009b 判成"应有 1 个人、画面 0 人"。
    if side in ("a", "b") and names:
        cast = names
    else:
        cast = on_screen or names
    spmap = _species_map(book)
    pets = [n for n in cast if _is_pet(n, spmap)]
    humans = [n for n in cast if n not in pets]
    if on_screen_count:
        # 视觉规划给的是"画面里几个人/几只"，不是名单长度
        humans_expected = int(on_screen_count)
    else:
        humans_expected = len(humans) if cast else None

    return {
        "key": key, "page_no": int(no), "side": side,
        "characters": cast,
        "humans": humans,
        "pets": pets,
        "people_expected": humans_expected,
        "pets_expected": len(pets) if pets else 0,
        "count": count if count is not None else text_count,
        "count_item": item or (_ITEM_CN.get(_COUNT_RE.search(text).group(2), "")
                               if _COUNT_RE.search(text) else ""),
        "count_from_text": text_count,
        "emotion": emotion,
        "no_smile": bool(forbid.get("no_smile") or plan.get("no_smile")),
        "no_tears": bool(forbid.get("no_tears")),
        "no_extra_person": bool(forbid.get("no_extra_person")) or len(names) == 1,
        "action_cn": action_cn,
        "avoid": (plan.get("avoid") or ""),
        "strict_frame": bool(plan.get("strict_frame")),
        "no_i2v": bool(plan.get("no_i2v")),
        "text": text,
        "caption": caption,
    }


# ---------------------------------------------------------------- 画面核对

_IMG_PROMPT = """你是儿童绘本的**故事逻辑审校员**。不要评价画风好坏，只核对事实。

这一页的故事设定：
- 应该出场的角色：{who}
- 画面里应该正好 {people} 个**人类小孩**，以及 {pets} 只**动物/宠物**{extra}
- 这个角色应该有的表情：{emotion_cn}（判定档位：{emotion}）
- 需要清点的道具：{count_rule}
- 正在做的事：{action}
- 必须避免：{avoid}

请**只输出 JSON**，严格按下面字段：
{{
 "people": 画面里有几个**人类小孩**（整数，只数人，狗/猫/玩偶不算人）,
 "animals": 画面里有几只动物/宠物（整数，没有就填 0）,
 "who": "你看到的是谁（一句话，按衣着发型描述）",
 "expression": "只能填 smile / sad / angry / crying / strained / neutral 之一",
 "tears": 脸上是否有眼泪（true/false）,
 "count_seen": 需要清点的道具实际数量（画面里**所有**该道具都算，包括散落在地上的；没有该道具就填 -1）,
 "extra_limbs": 画面里**任何**一个小孩是否多出第三只手/第三条胳膊/多余的肢体，或出现脱离身体的手（true/false）,
 "limb_issue": "若 extra_limbs 为 true，用一句话说明哪个孩子多画了什么；否则填空字符串",
 "has_text": 画面里有没有成句文字/对话气泡/标签（右下角半透明水印不算）,
 "issues": ["用一句中文说明最明显的问题，最多两条"]
}}
判断要求：
- people 和 animals 分开数，不要把小狗算成小孩，也不要把小孩算成动物。
- extra_limbs 要逐个小孩数手：正常每人正好两只手、两条胳膊。多出一只手、
  多一条胳膊、一只手悬空不连在身上，都填 true。看不清就填 false。
- expression 必须按你**实际看到**的眉毛、眼睛、嘴角填，不要按故事情节猜。
- 嘴角上扬、眼睛弯成月牙 = smile；嘴角向下、眉尾下垂 = sad；
  张嘴大哭并有泪 = crying；瞪眼皱眉咬牙 = angry；闭眼/皱眉/流汗但无泪 = strained。
- count_seen 要一个一个数清楚，不要估。
"""

_EMO_CN = {"happy": "开心、笑", "sad": "难过、低落", "angry": "生气、愤怒",
           "crying": "大哭、流泪", "strained": "用力、累、流汗（但不流泪）",
           "neutral": "平静"}


def _analyzer():
    from backend.services.vlm_client import ImageObjectAnalyzer
    return ImageObjectAnalyzer(config.image_analysis_url, config.image_api_key,
                               config.image_model)


def _strip_json(raw) -> Dict:
    if isinstance(raw, dict):
        return {} if raw.get("error") else raw
    text = str(raw or "")
    for block in (text, text[text.find("{"): text.rfind("}") + 1]):
        try:
            data = json.loads(block)
            if isinstance(data, dict):
                return data
        except Exception:
            continue
    return {}


def _as_int(v, default=-1) -> int:
    try:
        return int(float(str(v).strip()))
    except (TypeError, ValueError):
        m = re.search(r"-?\d+", str(v or ""))
        return int(m.group()) if m else default


def _as_bool(v, default=False) -> bool:
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("true", "yes", "1", "是", "有", "对")


def _emotion_label(raw: str) -> str:
    s = str(raw or "").strip().lower()
    for k in ("crying", "angry", "sad", "strained", "happy", "neutral"):
        if k in s:
            return k
    return "unknown"


def inspect_image(img: Path, facts: Dict) -> Dict:
    """VLM 核对一张图，返回 {seen, errors, warns}。"""
    who = "、".join(facts["characters"]) or "本镜头没有点名角色"
    count_rule = (f"「{facts['count_item']}」必须正好 {facts['count']} 个"
                  if facts.get("count") else "本页不要求精确数量（count_seen 填 -1）")
    prompt = _IMG_PROMPT.format(
        who=who, people=facts.get("people_expected") or "若干",
        pets=facts.get("pets_expected") or 0,
        extra="（多一个少一个都算错）" if facts.get("no_extra_person") else "",
        emotion_cn=_EMO_CN.get(facts.get("emotion") or "neutral", ""),
        emotion=facts.get("emotion") or "neutral",
        count_rule=count_rule,
        action=facts.get("action_cn") or "无特别要求",
        avoid=facts.get("avoid") or "—")
    try:
        raw = _analyzer()._call_non_stream({"image_path": str(img), "prompt": prompt})
    except Exception as e:
        return {"ok": False, "error": f"VLM 调用失败: {e}", "errors": [], "warns": []}

    d = _strip_json(raw)
    if not d:
        return {"ok": False, "error": "VLM 结果不可解析", "errors": [], "warns": []}

    seen = {
        "people": _as_int(d.get("people"), -1),
        "animals": _as_int(d.get("animals"), -1),
        "who": str(d.get("who") or ""),
        "expression": _emotion_label(d.get("expression")),
        "tears": _as_bool(d.get("tears")),
        "count_seen": _as_int(d.get("count_seen"), -1),
        "extra_limbs": _as_bool(d.get("extra_limbs")),
        "limb_issue": str(d.get("limb_issue") or "").strip(),
        "has_text": _as_bool(d.get("has_text")),
        "issues": [str(x) for x in (d.get("issues") or []) if str(x).strip()][:2],
    }
    errors, warns = [], []
    exp_people = facts.get("people_expected")
    if exp_people and seen["people"] >= 0 and seen["people"] != exp_people:
        errors.append(f"人数 {seen['people']} ≠ 应为 {exp_people}")
    exp_pets = facts.get("pets_expected") or 0
    if exp_pets and seen["animals"] >= 0:
        if seen["animals"] < exp_pets:
            errors.append(f"{'、'.join(facts.get('pets') or []) or '宠物'}没画出来"
                          f"（{seen['animals']} 只，应为 {exp_pets} 只）")
        elif seen["animals"] > exp_pets:
            # 多出来的动物是背景性质（p007b 小狗陪在旁边），不影响叙事与数数，
            # 只记 warn；只有"少画了"才动到剧情。
            warns.append(f"画面多出动物（{seen['animals']} 只，应为 {exp_pets} 只）")

    exp_emo = facts.get("emotion") or "neutral"
    if seen["expression"] == "smile" and exp_emo in ("sad", "angry", "crying", "strained"):
        errors.append(f"表情画成微笑，应为{_EMO_CN.get(exp_emo, exp_emo)}")
    if seen["expression"] == "crying" and facts.get("no_tears"):
        errors.append("画成流泪大哭，本页只该流汗/用力")
    if seen["tears"] and facts.get("no_tears"):
        errors.append("脸上有眼泪，本页不应该哭")
    if seen["expression"] == "crying" and exp_emo == "strained":
        errors.append("画成哭，应为用力（皱眉/出汗/咬牙）")

    exp_count = facts.get("count")
    if exp_count and seen["count_seen"] >= 0 and seen["count_seen"] != exp_count:
        errors.append(f"{facts.get('count_item') or '道具'} {seen['count_seen']} 个 ≠ 应为 {exp_count} 个")
    if exp_count and seen["count_seen"] < 0:
        # 数不到 = 画面里压根没这个可数对象（塔没画/被挡住），必须算硬错误。
        # 旧逻辑只记一条 warn，结果"没有塔"的图会被当成合格图定稿。
        errors.append(f"画面里没数到{facts.get('count_item') or '目标道具'}")

    if seen["extra_limbs"]:
        # 多手/多胳膊是儿童绘本里最刺眼的硬伤（第 12 页粉衣女孩被画出三只手），
        # 和"数字画错"同级：必须让生成闭环重画，不能只记 warn。
        errors.append(f"人物多出第三只手/多余肢体"
                      + (f"（{seen['limb_issue'][:30]}）" if seen["limb_issue"] else ""))

    if seen["has_text"]:
        warns.append("画面出现成句文字")
    return {"ok": True, "seen": seen, "errors": errors, "warns": warns}


# ---------------------------------------------------------------- 配音核对

_CLAUSE = re.compile(r"[^，。！？；、,.!?;\n]+")


def _grams(text: str) -> List[str]:
    s = re.sub(r"[^\u4e00-\u9fff]", "", text or "")
    return [s[i:i + 2] for i in range(len(s) - 1)]


def overlap(base: str, line: str) -> float:
    g = _grams(line)
    if not g:
        return 1.0
    b = set(_grams(base))
    return sum(1 for x in g if x in b) / len(g)


def inspect_audio(wav: Path, facts: Dict) -> Dict:
    """ASR 转写配音，与本页原文/旁白比对，抓串页与加戏。"""
    try:
        from backend.services.asr_client import create_asr
        text = create_asr(config.asr_url, config.asr_api_key, config.asr_model
                          ).transcribe(str(wav))
    except Exception as e:
        return {"ok": False, "error": f"ASR 失败: {e}", "errors": [], "warns": []}
    if not text:
        return {"ok": False, "error": "ASR 无结果", "errors": [], "warns": []}

    base = f"{facts.get('caption') or ''} {facts.get('text') or ''}"
    score = round(overlap(base, text), 2)
    suspicious = [c.strip() for c in _CLAUSE.findall(text)
                  if len(re.sub(r"[^\u4e00-\u9fff]", "", c)) >= 3
                  and overlap(base, c) < 0.34]
    errors, warns = [], []
    if score < 0.5:
        errors.append(f"配音与本页文字重合度只有 {score:.0%}，疑似串页")
    for c in suspicious:
        errors.append(f"配音出现本页没有的内容：{c}")
    return {"ok": True, "text": text, "overlap": score,
            "errors": errors[:3], "warns": warns}


# ---------------------------------------------------------------- 视频核对

def _montage(pairs: List[tuple], dst: Path) -> Optional[Path]:
    """把两帧并排拼成一张图，便于同一次 VLM 调用比对。"""
    try:
        import cv2
        from PIL import Image
        imgs = []
        for clip, frac, tag in pairs:
            cap = cv2.VideoCapture(str(clip))
            n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 1)
            cap.set(cv2.CAP_PROP_POS_FRAMES, max(0, int(n * frac)))
            ok, fr = cap.read()
            cap.release()
            if not ok:
                return None
            im = Image.fromarray(cv2.cvtColor(fr, cv2.COLOR_BGR2RGB))
            im.thumbnail((640, 360))
            imgs.append(im)
        w = sum(i.width for i in imgs) + 12 * (len(imgs) - 1)
        h = max(i.height for i in imgs)
        sheet = Image.new("RGB", (w, h), (255, 255, 255))
        x = 0
        for i in imgs:
            sheet.paste(i, (x, 0))
            x += i.width + 12
        sheet.save(dst)
        return dst
    except Exception:
        return None


_MOTION_PROMPT = """这是一段图生视频的「首帧」和「中段帧」并排放置（左=首帧，右=中段帧）。
请判断视频有没有擅自改动画面，只输出 JSON：
{"same_people": true/false, "people_left": 整数, "people_right": 整数,
 "turned": 人物是否**从背对/侧对镜头变成正脸朝镜头**（true/false）,
 "pose_changed": 姿势是否**大幅改变**（站立↔坐下/跪地、拥抱↔并排坐、蹲↔站）（true/false）,
 "expression_changed": true/false,
 "extra_limbs": 右图中是否比左图多出一只手/一条胳膊/多余的肢体（true/false）,
 "added_props": true/false, "issues": ["最多两条中文说明"]}
判定口径：
- 允许：衣服/头发飘动、眨眼、呼吸、手臂轻微摆动、表情小幅浮动。
- extra_limbs 只判"多出来的肢体"：右图里凭空多一只手、多一条胳膊、或一只
  脱离身体的手，填 true；两只手换个姿势不算。
- turned 只判"朝向翻转"，人物从站姿变坐姿不算 turned，请填 pose_changed。
- added_props 只判明显的**新道具/新特效**（多出一个气球、凭空出现水花）。"""


def inspect_motion(clip: Path, facts: Dict, tmp_dir: Path) -> Dict:
    tmp = tmp_dir / f"_motion_{clip.stem}.png"
    made = _montage([(clip, 0.02, "first"), (clip, 0.55, "mid")], tmp)
    if not made:
        return {"ok": False, "error": "抽帧失败", "errors": [], "warns": []}
    try:
        raw = _analyzer()._call_non_stream({"image_path": str(made), "prompt": _MOTION_PROMPT})
    except Exception as e:
        return {"ok": False, "error": f"VLM 调用失败: {e}", "errors": [], "warns": []}
    d = _strip_json(raw)
    errors, warns = [], []
    if d:
        if not _as_bool(d.get("same_people"), True):
            errors.append(f"视频中人数变化（{_as_int(d.get('people_left'))}→"
                          f"{_as_int(d.get('people_right'))}）")
        if _as_bool(d.get("turned")):
            errors.append("视频里人物转身/改变了朝向")
        if _as_bool(d.get("pose_changed")):
            # 构图被"重演"成另一个姿势（拥抱→并排坐）是硬伤，但只有在镜头
            # 明确要求锁帧（strict_frame）时才算错；其余镜头允许角色做出动作。
            (errors if facts.get("strict_frame") else warns).append(
                "视频中姿势大幅改变" + ("（该镜头要求锁帧）" if facts.get("strict_frame") else ""))
        # 微表情浮动是 i2v 的常态（脸红一点、委屈一点），不能当硬错误——
        # 否则每个镜头都会 FAIL，报告就没人看了。只有"该哭变笑"这种
        # 方向性错误才由关键帧那道关去卡。
        if _as_bool(d.get("expression_changed")):
            warns.append("视频中表情有轻微变化")
        if _as_bool(d.get("extra_limbs")):
            errors.append("视频里多出一只手/多余肢体")
        if _as_bool(d.get("added_props")):
            warns.append("视频里多出道具/特效")
    return {"ok": bool(d), "seen": d, "errors": errors, "warns": warns}


# ---------------------------------------------------------------- 汇总

def run(book: str, pages: Optional[List[int]] = None, do_audio: bool = True,
        do_motion: bool = True, log=print) -> Dict:
    data = load_book(book)
    out = data["out"]
    keys: List[str] = []
    for no, entry in (data["shots"] or {}).items():
        for sh in entry.get("shots") or []:
            keys.append(sh["clip_key"])
    split_nos = {str(e.get("source_page_no")) for e in (data["shots"] or {}).values()}
    for no in sorted(data["pages"], key=int):
        if no not in split_nos:
            keys.append(f"p{int(no):03d}")
    keys.sort(key=lambda k: (int(k[1:4]), k[4:]))
    if pages:
        keys = [k for k in keys if int(k[1:4]) in set(pages)]

    tmp = Path(tempfile.mkdtemp(prefix="storycheck_"))
    report: Dict[str, Dict] = {}
    for key in keys:
        facts = facts_for(data, key)
        row = {"facts": facts, "errors": [], "warns": []}
        kf = out / "keyframes" / f"{key}_redraw.png"
        if kf.exists():
            res = inspect_image(kf, facts)
            row["image"] = res
            row["errors"] += res.get("errors") or []
            row["warns"] += res.get("warns") or []
        else:
            row["warns"].append("缺关键帧")

        clip = out / "clips" / f"{key}.mp4"
        if do_motion and clip.exists():
            res = inspect_motion(clip, facts, tmp)
            row["motion"] = res
            row["errors"] += res.get("errors") or []
            row["warns"] += res.get("warns") or []

        if do_audio and not facts["side"]:
            wav = data["root"] / "audio" / f"p{facts['page_no']:03d}.wav"
            if wav.exists():
                res = inspect_audio(wav, facts)
                row["audio"] = res
                row["errors"] += res.get("errors") or []

        status = "FAIL" if row["errors"] else ("WARN" if row["warns"] else "OK")
        report[key] = {"status": status, **row}
        log(f"[{status:<4}] {key:<7} 应为 {facts.get('people_expected')} 人"
            + (f"+{facts['pets_expected']}宠" if facts.get("pets_expected") else "")
            + f" / {facts.get('count_item') or '-'}{facts.get('count') or '-'} / "
            f"{facts.get('emotion')}"
            + ("  ← " + "；".join(row["errors"][:2]) if row["errors"] else ""))

    payload = {"book": book, "checked_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
               "pages": report}
    dst = out / "structured" / "story_check.json"
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    log(f"[story_check] 报告：{dst}")
    return payload


def summary(payload: Dict) -> Dict[str, int]:
    n = {"OK": 0, "WARN": 0, "FAIL": 0}
    for row in payload.get("pages", {}).values():
        n[row["status"]] = n.get(row["status"], 0) + 1
    return n
