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

# 元指令残留：模型/调用方偶发把"用温柔安抚的语气说："这类提示写进正文。
# 一旦进 TTS 就会被原样念出来，这里无条件剥掉（句中型要求跟冒号，避免误伤正常句子）。
_META_IN = re.compile(
    r"(?:用|以|带着)[^，。！？；：\n]{0,12}?(?:语气|口吻|语调|腔调|声音|情绪)"
    r"[^。！？\n]{0,6}?(?:来|去)?(?:说|念|读|讲|朗读|讲述)[：:]\s*")
_META_HEAD = re.compile(
    r"^(?:用|以|带着|采用)?[^，。！？；：\n]{0,12}?(?:语气|口吻|语调|腔调|声音|情绪)"
    r"[^。！？\n]{0,6}?(?:来|去)?(?:说|念|读|讲|朗读|讲述)[：:，,]?\s*")
# 无动词形式：句首直接是"温柔安抚的语气：……"
_META_HEAD2 = re.compile(
    r"^[^，。！？；：\n]{0,14}?(?:语气|口吻|语调|腔调|情绪)[：:，,]\s*")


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
    # 3) 元指令（"用X语气说："）剥掉，最多剥三层，防止嵌套
    for _ in range(3):
        s2 = _META_HEAD2.sub("", _META_HEAD.sub("", _META_IN.sub("", s)))
        if s2 == s:
            break
        s = s2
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
    """判断这段文本是否值得送进 TTS。

    中文正文：至少 4 个汉字，且字母数字噪声占比不能太高。
    英文绘本：没有汉字时不能一律判死——旧逻辑要求 >=4 个汉字，
    导致 27 页英文绘本的旁白被整本判成"读不出来"、只留音效+静音。
    但也不能放行 vlm_description / bbox / xxx 这类结构化残留，
    所以英文必须"多单词、成句、没有怪符号"才放行。
    """
    s = str(text or "").strip()
    if not s:
        return False
    cn = len(re.findall(r"[\u4e00-\u9fff]", s))
    if cn >= min_cn:
        # 字母数字占比过高（>40%）也判为不可读
        noise = len(re.findall(r"[A-Za-z0-9]", s))
        return noise <= max(2, int(len(s) * 0.4))
    # 纯英文/拉丁文本：单个字段名（vlm_description、bbox）不成句，直接拦掉
    words = re.findall(r"[A-Za-z][A-Za-z'\-]*", s)
    letters = sum(len(w) for w in words)
    if len(words) < 3 or letters < 8:
        return False
    # 允许空格与常见标点；花括号、竖线、下划线密集出现说明是结构化残留
    bad = len(re.findall(r"[^\w\s.,!?;:'’\-]", s))
    return bad <= 2


# ---------------- 阅读页展示净化 ----------------
# 英文绘本的理解阶段偶尔会把中文场景描述、招牌碎片、拼音重影字写进
# caption / vlm_description，直接显示在阅读页就是「乱码」。
# 这里只对孩子真正看到的文本做收敛：中文书原样放行（零回归），
# 英文书一律剔除汉字、中文标点、孤立大写招牌词与过短碎片。
_CJK_DISPLAY = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\u3000-\u303f\uff00-\uffef]")
_ALL_CAPS_JUNK = re.compile(r"^[A-Z\s]{1,14}$")


def clean_display_text(text: str, english_only: bool = False) -> str:
    """收敛阅读页要显示的文本。

    english_only=False（中文绘本）：只去掉生成期内部记号，其余原样返回。
    english_only=True （英文绘本）：中文描述、孤立招牌大字、单字母碎片
    全部剔除，只留下成句的英文正文。
    """
    s = str(text or "").strip()
    if not s:
        return ""
    s = re.sub(r"<SFX>.*?</SFX>", "", s, flags=re.S)
    s = re.sub(r"<[^>]{0,60}>", "", s)
    if not english_only:
        return s.strip()
    kept = []
    for line in s.splitlines():
        # 汉字/中文标点抠掉即可，别把同一行里的英文正文一起丢掉：
        # "A green moon elf jumps out. 公主被吓了一跳" 应保留前半句。
        line = _CJK_DISPLAY.sub(" ", line)
        # 只去空白：英文句尾的 . ! ? 是正文的一部分，不能当标点残渣抹掉
        line = re.sub(r"\s{2,}", " ", line).strip()
        if not line or not re.search(r"[A-Za-z]{2,}", line):
            continue                              # 纯中文描述/纯标点 → 整行丢
        if _ALL_CAPS_JUNK.match(line):            # ISOORE / KEARATE / POPCORN
            continue
        if len(line) < 4:
            continue
        kept.append(line)
    return "\n".join(kept).strip()


def looks_english_book(captions) -> bool:
    """按段级 caption 的汉字占比判断这是不是英文绘本。

    中文绘本的 caption 几乎全是汉字；英文绘本即使混进一点中文噪声，
    汉字占比也远低于 5%。判断不出来时一律按中文书处理（不改动展示）。
    """
    caps = [str(c or "") for c in captions]
    if not caps:
        return False
    total = sum(len(c) for c in caps)
    cn = sum(len(re.findall(r"[\u4e00-\u9fff]", c)) for c in caps)
    return total > 0 and cn <= max(1, int(total * 0.05))


# ---------------- OCR 噪声清洗 ----------------
# 绘本页脚的出版信息、水印、页码装饰经常被 OCR 当成正文，读出来就是
# "中中心""X8X五"这种怪词（用户反馈第 11 页语音说的字不对，就是这个）。
_FOOTER_WORDS = ("版权所有", "出版", "出版社", "ISBN", "定价", "印刷", "编", "著",
                 "仅供", "赛题", "内部资料", "翻版必究", "阅读树", "学而思",
                 "中心", "有限公司", "www.", "http")
# 名字 + 冒号（"花花："）是排版里的说话人标记，不是要读出来的内容
_SPEAKER = re.compile(r"^\s*([\u4e00-\u9fff]{2,4})\s*[：:]\s*$")
_JUNK_MIXED = re.compile(r"^[A-Za-z0-9Xx×%·\-—_\s]{1,8}$")


def clean_ocr(text: str, blocks=None) -> str:
    """把 OCR 原文收敛成"可以读、也可以给人看"的正文。

    规则：
    1. 丢掉置信度低且很短的块（多为装饰、页码、印章）；
    2. 丢掉页脚出版信息 / 水印词；
    3. 丢掉 "X8X五""中中心" 这类混合乱码；
    4. 丢掉单独的说话人标记（"花花："），保留后面的台词；
    5. 相邻的行拼回自然句子（绘本正文常被排版拆成多行）。
    """
    lines = []
    if blocks:
        for b in blocks:
            t = str(b.get("text") or "").strip()
            if not t:
                continue
            conf = b.get("conf")
            if conf is not None and conf < 0.62 and len(t) <= 6:
                continue
            lines.append(t)
    if not lines:
        lines = [x.strip() for x in str(text or "").splitlines() if x.strip()]

    kept = []
    for t in lines:
        if any(w in t for w in _FOOTER_WORDS):
            continue
        if _JUNK_MIXED.match(t):
            continue
        if _SPEAKER.match(t):
            continue
        han = len(re.findall(r"[\u4e00-\u9fff]", t))
        if han == 0:
            continue
        kept.append(t)

    out = ""
    for t in kept:
        if out and not re.search(r"[。！？…”』」]$", out):
            out += t          # 上一行没说完，直接接上
        elif out:
            out += t
        else:
            out = t
    return out.strip()
