"""朗读净化：任何要进 TTS（或给孩子看）的文本，都先过这一层。

背景：模型偶尔会把 JSON/字典串、占位符、舞台提示当成正文返回，
直接送进语音合成就会念出"vlm_description""bbox""斜杠""xxx"这类杂音。
这里做一次统一收敛：只保留能读出来的中文正文，读不出来的宁可整段丢掉。
"""

import re

# 明显的模板占位符 / 结构化残留
_PLACEHOLDERS = re.compile(
    r"\b(xxx+|XXX+|TODO|N/?A|null|None|undefined|nan)\b", re.I)
_KEYS = re.compile(
    r"(vlm_description|image_regions|narrative_event|age_fit|bbox|region_type|"
    r"characters|scene|emotion|chapter_title|chapter_summary|story_title)\b", re.I)
_TAGS = re.compile(r"<[^>]{0,40}>")                 # <SFX>...</SFX> 之外的尖括号残留
_MARKDOWN = re.compile(r"[*#~`|\\]+")
_BRACKET_JSON = re.compile(r"[\[\]{}]")
_QUOTED_KEY = re.compile(r"['\"]?[A-Za-z_][A-Za-z0-9_]{1,20}['\"]?\s*[:：]\s*")  # "key": 形式（只砍英文字段名，保留“阿吉：”这种角色标注）
_SLASH = re.compile(r"(?<!\d)[/／\\\\]+(?!\d)")

# 短舞台提示：（笑）/（轻声地）/（旁白）——念出来很出戏
_STAGE = re.compile(r"[（(][^（()）]{1,8}[)）]")
_STAGE_WORDS = ("笑", "哭", "轻声", "大声", "开心", "难过", "兴奋", "温柔", "旁白",
                "音效", "动作", "地说", "地问", "地", "说", "唱", "喊", "叹")

_DUP_PUNCT = re.compile(r"([，。！？、；：,.!?;:])\1+")
_SPACE = re.compile(r"\s{2,}")


def speakable(text: str, drop_stage: bool = True) -> str:
    """把任意生成文本收敛成"能朗读的中文"。"""
    s = str(text or "").strip()
    if not s:
        return ""
    s = s.replace("\\n", " ").replace("\\t", " ")   # 模型把换行写成字面量 \n

    # 1) 结构化残留先剥壳：整段像 JSON/字典时，只留描述字段
    if ("{" in s and ("vlm_" in s or "bbox" in s or "image_regions" in s)) or s.startswith("{") \
            or (s.startswith("{'") and "'" in s):
        m = re.search(r"['\"]?(?:vlm_description|description|summary)['\"]?\s*[:：]\s*['\"]([^'\"]+)", s)
        if m:
            s = m.group(1)
        else:
            return ""

    # 2) 逐层清洗
    s = _TAGS.sub("", s)
    s = _KEYS.sub("", s)
    s = _QUOTED_KEY.sub("", s)
    s = _PLACEHOLDERS.sub("", s)
    s = _BRACKET_JSON.sub("", s)
    s = _MARKDOWN.sub("", s)
    s = _SLASH.sub("", s)
    if drop_stage:
        def _drop(m):
            inner = m.group(0)[1:-1]
            return "" if any(w in inner for w in _STAGE_WORDS) else m.group(0)
        s = _STAGE.sub(_drop, s)

    s = _DUP_PUNCT.sub(r"\1", s)
    s = _SPACE.sub(" ", s)
    s = re.sub(r"[（(]\s*[)）]|[《【「]\s*[》】」]", "", s)   # 被掏空的括号
    s = re.sub(r"\s+([，。！？])", r"\1", s)
    s = s.replace("：", "，") if s.count("：") > 1 else s
    return s.strip(" ，。、；… \t\n")


def is_speakable(text: str, min_cn: int = 4) -> bool:
    """中文占比太低说明是读不出来的乱码，交给调用方跳过（宁可静音也别念杂音）。"""
    s = str(text or "").strip()
    if not s:
        return False
    cn = len(re.findall(r"[\u4e00-\u9fff]", s))
    if cn < min_cn:
        return False
    # 字母数字占比过高（>40%）也判为不可读
    noise = len(re.findall(r"[A-Za-z0-9]", s))
    return noise <= max(2, int(len(s) * 0.4))
