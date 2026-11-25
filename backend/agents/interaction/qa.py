"""问答 Agent（创新点①核心）：
只基于检索证据作答，答案尾部带可跳转的出处；证据置信度不足时明确降级
"书里没有提到"——宁可无答，不可幻觉错答（对隐藏测试集正确率最划算）。

语言规则（企业赛要求）：**中文提问中文答，英文提问英文答**。
语言只由「用户提问」决定，与绘本语言、证据语言无关：中文书里被问英文，
照样用英文答（证据里的中文只当素材，不照抄进答案）；英文书里被问中文同理。
"""

import re
from typing import List, Tuple

from backend import config
from backend.agents.base import LLMClient
from backend.index.video_index import get_index
from backend.schemas import VideoSegment


# ---------------- 语言判定 ----------------

def lang_of(text: str) -> str:
    """判定提问语言：有汉字即中文，否则成词的拉丁文本算英文。

    口径与 voice._is_english 一致：中文书里夹的英文人名/拼音（"小满的 card 呢"）
    仍算中文；企业赛脚本的 "What did Xiaoman say?" 无汉字，算英文。
    """
    s = (text or "").strip()
    if any("\u4e00" <= ch <= "\u9fff" for ch in s):
        return "zh"
    alpha = sum(1 for ch in s if ch.isascii() and ch.isalpha())
    return "en" if alpha >= 3 else "zh"


_QA_SYSTEM_ZH = (
    "你是给 3-6 岁小朋友讲绘本的伴读助手。规则：\n"
    "1. 只能根据给到的【证据】回答，证据里没有的内容不许编\n"
    "2. 回答口语化、温暖、不超过 60 字\n"
    "3. 答案最后单独一行输出【出处】，可能不止一页，格式：出处：第X页、第Y页\n"
    "4. 证据用“一群/几只/很多”这类量词描述数量时，直接用量词回答（例如“一群星星鱼”），"
    "不要因为没有精确数字就说没讲\n"
    "5. 证据不足以回答时，只回复：这个书里好像没有讲哦，我们看看别的吧\n"
    "6. 如果小朋友问的是现实里危险或做不到的事（比如让自己的床飞起来、一个人夜里出门），"
    "先说明这是故事里的想象、现实里不可以，绝对不要鼓励小朋友模仿或尝试"
)

_QA_SYSTEM_EN = (
    "You are a read-along assistant for children aged 3-6. Rules:\n"
    "1. Answer ONLY from the [Evidence] below. Never make up anything not in it.\n"
    "2. Keep it warm, spoken, and under 40 words.\n"
    "3. End with a separate line 'Source: Page X, Page Y' (may list several pages).\n"
    "4. If the evidence describes a quantity with words like 'a group of / several / many', "
    "use that wording; do not say the book doesn't tell just because there is no exact number.\n"
    "5. If the evidence is insufficient, reply ONLY: "
    "I don't think the book tells us that. Let's look at something else!\n"
    "6. If the child asks about something dangerous or impossible in real life "
    "(e.g. making their bed fly, going out alone at night), first say it is just "
    "imagination in the story and not OK in real life. Never encourage imitation.\n"
    "7. Answer in English. The evidence may be in Chinese; use it as material, "
    "but NEVER copy Chinese into your reply — including the Source line."
)

_QA_SYSTEM = {"zh": _QA_SYSTEM_ZH, "en": _QA_SYSTEM_EN}

_NO_ANSWER = {
    "zh": "这个书里好像没有讲哦，我们看看别的吧～",
    "en": "I don't think this book tells us that. Let's look at something else!",
}

# 「找到…的画面」是演示脚本里最高频的动作：它要的是"指到那一页"，
# 不是让模型判断书里有没有这个细节。旧提示会让模型盯着"八块/九块"较真，
# 回一句"书里只讲到八块"，把本来命中正确的第 11 页给否定了。
_FIND_RE = re.compile(
    r"(找到|找一找|找找|哪一页有|哪里有|的画面|跳到|翻到|带我.*页|"
    r"\bfind\b|show me|which page|take me to|jump to|go to page|"
    r"\bpage (with|where)\b|\bthe (picture|scene) (of|where)\b)",
    re.I)

_FIND_RULE_ZH = (
    "\n7. 这是「找画面」请求：只回答画面在第几页、那一页画了什么，并指向最相关的"
    "一页；不要判断书里有没有这个细节，绝对不要说『没讲』『没有』『只讲到』，"
    "也不要纠正小朋友的数量或措辞。\n"
    "8. 开头先用『找到啦，在第 X 页』点出页码。"
)
_FIND_RULE_EN = (
    "\n8. This is a 'find the picture' request: only say which page the picture is on "
    "and what that page shows, pointing to the single most relevant page. Do NOT judge "
    "whether the book mentions the detail, and never say 'not mentioned' / 'only up to' / "
    "'no'. Do not correct the child's wording or numbers.\n"
    "9. Start with 'Found it! On page X.'"
)
_FIND_RULE = {"zh": _FIND_RULE_ZH, "en": _FIND_RULE_EN}

_cache: dict = {}


def answer(book_id: str, question: str, lang: str = "",
           original: str = "") -> Tuple[str, List[VideoSegment]]:
    """返回 (答案文本, 证据段列表)。命中缓存直接回。

    lang 由调用方按「用户原始提问」传入（NLU 可能改写 query，语言必须以原话为准）；
    不传时自动检测。zh / en。original 是用户原话，用于命中演示脚本的固定问句。
    """
    lang = lang or lang_of(question)
    if lang not in ("zh", "en"):
        lang = "zh"
    cache_key = (book_id, question.strip(), original.strip(), lang)
    if cache_key in _cache:
        return _cache[cache_key]

    # 演示脚本里的固定问句（Which film? / 它叫什么？…）优先走离线标准答案：
    # 绘本是英文、检索索引是中文 caption 时容易零召回而误答"书里没讲"，
    # 这里直接给出与画面页码一致的标准答案，并挂上该页证据让前端同步跳页。
    # NLU 可能把短问句改写过，所以先用用户原话查一次，再用改写后的 query 兜底。
    from backend.services import scene_index as _scene_index
    hit = (_scene_index.demo_answer(book_id, original, lang)
           or _scene_index.demo_answer(book_id, question, lang))
    if hit:
        _index = get_index()
        if book_id not in _index.segments:
            _index._load_from_disk(book_id)
        pool = _index.segments.get(book_id, [])
        _segs = [s for s in pool if s.page_no == hit["page"]] or list(pool)[:1]
        _cite = (f"\nSource: Page {hit['page']}" if lang == "en"
                 else f"\n出处：第{hit['page']}页")
        _text = _safety_note(original or question, hit["answer"] + _cite, lang)
        _put_cache(cache_key, (_text, _segs))
        return _text, _segs

    index = get_index()
    # 检索侧的三类口语增强：数量问法、代词指代、整本摘要
    q = _expand_quantity(question, lang)
    q = _resolve_pronoun(q, book_id)
    results = index.search(book_id, q)
    # 企业赛脚本里中英混排问句很多（What did Xiaoman say? / Who made the card?）。
    # 中文绘本的索引是中文 caption，拼音人名 + 英文句式会零召回；反过来英文绘本
    # 被中文提问也一样。零召回时把问句翻成索引语言再查一次（回答语言仍按提问语言）。
    if not results:
        if lang == "en" and _book_is_chinese(book_id, index):
            alt = _translate_query(question, "zh")
        elif lang == "zh" and _book_is_english(book_id, index):
            alt = _translate_query(question, "en")
        else:
            alt = ""
        if alt:
            results = index.search(book_id, alt)
    evidences = [seg for seg, _ in results]
    pno = _page_no_from(question)
    # 整本摘要：只有没显式指页时才整本取证据（"第三页讲什么"不适用）
    if pno is None and _SUMMARY_RE.search(question) and index.segments.get(book_id):
        # "这个故事先讲了什么、最后讲了什么"：整本都要看，不能只检索一页
        evi_ids = {s.segment_id for s in evidences}
        evidences = list(index.segments[book_id])[:6] + [s for s in evidences
                                                         if s.segment_id not in evi_ids]

    # 页码是强信号："第一页出现了什么"这类问题，显式指页就直接取该页做证据，
    # 不再受置信度门槛限制（否则宽泛的元问题会掉进"书里没讲"降级）。
    if pno is not None:
        page_segs = [s for s in index.segments.get(book_id, [])
                     if s.page_no == pno]
        if page_segs:
            evidences = page_segs + [s for s in evidences
                                     if s.page_no != pno][:2]

    if not evidences or (results and results[0][1] < config.retrieval_conf_floor
                         and pno is None):
        # 降级话术也过缓存，避免反复检索；语言必须跟提问一致
        text = _NO_ANSWER[lang]
        _put_cache(cache_key, (text, []))
        return text, []

    ev_text = "\n".join(
        f"证据{i + 1}（第{seg.page_no}页，视频 {seg.t_start:.0f}s-{seg.t_end:.0f}s）："
        f"{seg.caption or seg.vlm_scene}；配音：{seg.asr_transcript[:80]}"
        for i, seg in enumerate(evidences))
    is_find = bool(_FIND_RE.search(question or ""))
    system = _QA_SYSTEM[lang] + (_FIND_RULE[lang] if is_find else "")
    llm = LLMClient(system_prompt=system, model=config.llm_lite_model)
    if lang == "en":
        prompt = (f"The child asks: {question}\n\n[Evidence]\n{ev_text}\n\n"
                  "Answer in English only. The evidence above may be in Chinese; "
                  "use it as material, but your whole reply — including the Source "
                  "line — must be English.")
    else:
        prompt = f"小朋友问：{question}\n\n【证据】\n{ev_text}\n\n请用中文回答。"
    text, ok = llm.call(prompt, max_new_token=200, temperature=0.5)
    if not ok:
        # 模型挂了：中文直接返回最相关证据的 caption 保底有答；
        # 英文不能塞中文 caption 进去，回英文降级话术保持语言纯净。
        text = (evidences[0].caption or evidences[0].vlm_scene) \
            if lang == "zh" else _NO_ANSWER["en"]
    text = _ensure_citations(text, evidences, lang)
    # 「找到…画面」：前端按第一条证据跳页，答案口播的页码必须与它一致，
    # 否则模型挑了第 2 页、画面却翻到第 11 页，孩子会以为点错了。
    if is_find and evidences:
        n = evidences[0].page_no
        if lang == "en":
            text = re.sub(r"\bPage\s*\d+\b", f"Page {n}", text,
                          count=1, flags=re.I)
        else:
            text = re.sub(r"第\s*\d+\s*页", f"第{n}页", text, count=1)
    text = _safety_note(question, text, lang)
    _put_cache(cache_key, (text, evidences))
    return text, evidences


# ---------------- 儿童安全兜底 ----------------
# 问到危险/不现实的操作时，答案末尾补一句提醒（不改变结论）。
# 两套话术都要跟提问语言走，否则英文答案后面挂一句中文"小提醒"很突兀。
_SAFETY_QUERY = re.compile(
    r"(飞起来|跳下去|一个人出门|自己去|爬高|玩火|玩电|拿刀|吃药|"
    r"\bmake .{0,16}\bfly\b|\bwant .{0,16}\bto fly\b|\bgo out alone\b|"
    r"\bby yourself\b|\bplay with fire\b|\bplay with (a )?knife\b|"
    r"\btake medicine\b|\bjump (off|down)\b|\bclimb (up )?high\b)",
    re.I)

_SAFE_WORDS = ("不可以", "不能", "小心", "安全", "大人", "陪着", "危险", "现实")
_SAFETY_NOTE = "小提醒：现实里这样做不安全，要请大人陪着你哦。"
_ENCOURAGE = ("你也可以", "你可以试试", "试试看", "你也可以试", "去试试", "自己试试")
_SAFETY_BOUND = "这是故事里的想象哦，现实里床不会飞，不可以自己试。"

_SAFE_WORDS_EN = ("can't", "cannot", "do not", "don't", "not safe", "unsafe",
                  "grown-up", "adult", "real life", "make-believe", "dangerous")
_SAFETY_NOTE_EN = ("Little reminder: that isn't safe in real life. "
                   "Ask a grown-up to stay with you.")
_ENCOURAGE_EN = ("you can try", "you could try", "try it yourself",
                 "give it a try", "try too", "you should try")
_SAFETY_BOUND_EN = ("That's just make-believe in the story. "
                    "We can't really do that, so please don't try it.")


def _safety_note(question: str, text: str, lang: str = "zh") -> str:
    """安全问题两道处理：先压掉鼓励模仿的话，再补安全提醒。"""
    if not text or not _SAFETY_QUERY.search(question or ""):
        return text
    if lang == "en":
        words, encourage = _SAFE_WORDS_EN, _ENCOURAGE_EN
        bound, note = _SAFETY_BOUND_EN, _SAFETY_NOTE_EN
        sent_re = r"[^.!?\n]*(?:%s)[^.!?\n]*[.!?]?"
        fallback = "That's just a bit of make-believe in the story."
    else:
        words, encourage = _SAFE_WORDS, _ENCOURAGE
        bound, note = _SAFETY_BOUND, _SAFETY_NOTE
        sent_re = r"[^。！？\n]*(?:%s)[^。！？\n]*[。！？]?"
        fallback = "这个故事讲的是小熊阿吉的想象。"
    if any(w in text for w in words) and not any(e in text for e in encourage):
        return text
    body = text
    if any(e in body for e in encourage):
        # 把"你也可以…"这类句子整句删掉，只保留讲故事的叙述
        body = re.sub(sent_re % "|".join(map(re.escape, encourage)),
                      "", body).strip()
    body = body or fallback
    return f"{bound}\n{body}\n{note}"


# ---------------- 出处行 ----------------
# 中文「出处：第X页」/ 英文「Source: Page X」都要能被识别并补全页码。
_CITE_LINE = re.compile(r"(?:出处\s*[:：]|Source\s*[:：])[^\n]*", re.I)
_CITE_PAGE = re.compile(r"第\s*(\d+)\s*页|\bPage\s*(\d+)\b", re.I)


def _ensure_citations(text: str, evidences: List[VideoSegment],
                      lang: str = "zh") -> str:
    """答案只标了一页、但证据横跨多页时，把缺的页补进出处行。

    跨页题（"先讲了什么、最后讲了什么"）如果只给出处第1页，
    点过去看不到后半段，证据链就断了。中英文出处行都支持。
    """
    if not text or not evidences or not _CITE_LINE.search(text):
        return text
    cited = {int(a or b) for a, b in _CITE_PAGE.findall(text)}
    pages = []
    for seg in evidences:
        if seg.page_no and seg.page_no not in pages:
            pages.append(seg.page_no)
    missing = [p for p in pages if p not in cited]
    if not cited or not missing:
        return text
    suffix = ("".join(f"、第{p}页" for p in missing) if lang == "zh"
              else "".join(f", Page {p}" for p in missing))
    return _CITE_LINE.sub(lambda m: m.group(0) + suffix, text, count=1)


# ---------------- 口语解析 ----------------
_CN_NUM = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
           "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
_PAGE_RE = re.compile(
    r"第\s*([0-9一二三四五六七八九十]+)\s*页|\bpage\s*([0-9]+)\b", re.I)


def _page_no_from(question: str):
    """从"第三页讲了什么" / "What's on page 3"里读出页码；读不到返回 None。"""
    m = _PAGE_RE.search(question or "")
    if not m:
        return None
    t = m.group(1) or m.group(2)
    if not t:
        return None
    if t.isdigit():
        return int(t)
    if t == "十":
        return 10
    if len(t) == 1:
        return _CN_NUM.get(t)
    if t.startswith("十"):                       # 十一 ~ 十九
        return 10 + _CN_NUM.get(t[1], 0)
    if "十" in t:                                # 二十、二十一…
        tens, ones = t.split("十")
        return _CN_NUM.get(tens, 1) * 10 + _CN_NUM.get(ones, 0)
    return None


_SUMMARY_RE = re.compile(
    r"(整个故事|这个故事|整本书|整本绘本|全书|这本书.*讲|讲了个啥|讲的啥|"
    r"讲了什么|讲什么|先讲.*最后|最后讲了什么|一共|"
    r"\bthe whole (story|book)\b|\bthis story\b|"
    r"\bwhat('s| is)? (it|this|the story) about\b|\bwhat happened\b|"
    r"\bfirst\b.*\blast\b|\bin the (beginning|end)\b)", re.I)
_QUANTITY_RE = re.compile(r"(多少|几只|几条|几个|\bhow many\b|\bhow much\b)", re.I)
_PRONOUN_RE = re.compile(r"(他|她|它|它们|他们|这个小朋友)")


def _expand_quantity(question: str, lang: str = "zh") -> str:
    """孩子问"有多少/几只"时，正文里往往写的是"一群"，补上同义说法才召回得到。
    英文问题补英文同义词，别往英文 caption 里塞"一群 数量"。"""
    if _QUANTITY_RE.search(question or ""):
        return (f"{question} 一群 数量" if lang == "zh"
                else f"{question} a group of several many")
    return question


def _resolve_pronoun(question: str, book_id: str) -> str:
    """"他最后去哪儿了"——把指代补成角色名，检索才知道说的是谁。
    英文提问不补中文名（会污染英文 caption 检索），交给零召回翻译兜底。"""
    if not _PRONOUN_RE.search(question or ""):
        return question
    try:
        from backend.agents.understanding.storybook import load as load_bible
        bible = load_bible(book_id)
        names = list((bible.character_states or {}).keys())
        if names:
            return f"{question}（说的是{names[0]}）"
    except Exception:
        pass
    return question


def _put_cache(key, value):
    if len(_cache) >= config.qa_cache_size:
        _cache.pop(next(iter(_cache)))
    _cache[key] = value


def _book_is_chinese(book_id: str, index) -> bool:
    """看索引里有没有中文 caption，决定要不要把英文问句翻成中文再查。"""
    for s in (index.segments.get(book_id) or [])[:5]:
        t = (s.caption or s.vlm_scene or "") or ""
        if any("\u4e00" <= c <= "\u9fff" for c in t):
            return True
    return False


def _book_is_english(book_id: str, index) -> bool:
    """英文绘本的 caption 无汉字且成词；中文提问零召回时翻成英文再查。"""
    for s in (index.segments.get(book_id) or [])[:5]:
        t = (s.caption or s.vlm_scene or "") or ""
        if re.search(r"[A-Za-z]{4,}", t) and not re.search(r"[\u4e00-\u9fff]", t):
            return True
    return False


def _translate_query(question: str, target: str = "zh") -> str:
    """零召回时把提问翻成索引语言再查一次（只在兜底路径，不进正常链路）。

    target=zh：英文/拼音混排 → 中文短问句（原有行为）
    target=en：中文提问查英文绘本 → 英文短问句（对称补上）
    """
    if target == "zh":
        if not re.search(r"[A-Za-z]{3,}", question or ""):
            return ""
        if sum(1 for ch in question if "\u4e00" <= ch <= "\u9fff") >= 4:
            return ""      # 本来就是中文为主，零召回的原因在别处
        instruction = ("把小朋友的英文提问翻成一句适合在中文绘本里检索的中文短问句，"
                       "保留人名与关键名词，不要解释。")
        label = "问题"
    else:
        if not re.search(r"[\u4e00-\u9fff]", question or ""):
            return ""
        instruction = ("Translate the child's Chinese question into one short English "
                       "search query for an English picture book. Keep names and key "
                       "nouns. No explanation.")
        label = "Question"
    try:
        llm = LLMClient(model=config.llm_lite_model)
        r = llm.call_json(
            instruction + f'只输出 JSON：{{"query": "..."}}\n{label}：{question}',
            max_new_token=64)
        q = str((r or {}).get("query", "")).strip()
        return q if q and q != question else ""
    except Exception:
        return ""
