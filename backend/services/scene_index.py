#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""绘本演示场景索引（data/scene_index.json 的读取层）。

给「找到 X 的画面 / 查找文字 / 高亮文字 / 点击画面物体 / 脚本问句」提供
离线、零延迟、确定性的答案，不依赖上游 VLM 或 LLM：

* find_scene  —— 中文视觉短语 -> 页码（"找到机器人的画面" -> 13）
* lookup_text —— 画面上的文字 -> 页码 + 相对坐标（POPCORN / KARATE 这类
                 招牌字没有被 OCR 收进 ocr_blocks，只能靠索引）
* hotspots    —— 某页可点击物体（点中即暂停 + 弹信息卡）
* demo_answer —— 企业赛脚本里的固定问句 -> 标准答案 + 出处页

只认 scene_index.json 里登记过的书；其它书返回 None/空，原逻辑零回归。
"""

import json
import re
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

from backend import config

_FILE = config.DATA_DIR / "scene_index.json"
_cache: Optional[dict] = None
_cache_mtime: float = 0.0
_lock = threading.Lock()

_PUNCT = re.compile(
    r"[\s\u3000，。！？、；;,.!?~…:：\"'“”‘’()（）\[\]【】|/\\\-]+")
_LEAD = re.compile(
    r"^(?:找到|找一找|找找|帮我找|寻找|查找|搜一搜|搜一下|搜|"
    r"show me|find|take me to|jump to|go to page)\s*", re.I)
_TAIL = re.compile(r"(?:的画面|画面|的图片|图片|那一页|在哪一页|在哪里)\s*$")


def _norm(s: Any) -> str:
    """归一化：去标点空白、统一小写。'Kung Fu' 与 'kungfu' 视为同一个词。"""
    return _PUNCT.sub("", str(s or "").lower())


def _load() -> dict:
    """读取索引；文件被改动时自动重载，避免「改了 JSON 但旧服务进程一直用内存旧数据」。"""
    global _cache, _cache_mtime
    try:
        mtime = _FILE.stat().st_mtime if _FILE.is_file() else 0.0
    except OSError:
        mtime = 0.0
    if _cache is None or mtime != _cache_mtime:
        with _lock:
            if _cache is None or mtime != _cache_mtime:
                if _FILE.is_file():
                    try:
                        _cache = json.loads(_FILE.read_text(encoding="utf-8"))
                    except (ValueError, OSError):
                        _cache = {"books": {}}
                else:
                    _cache = {"books": {}}
                _cache_mtime = mtime
    return _cache


def book(book_id: str) -> dict:
    return (_load().get("books") or {}).get(book_id) or {}


def has_book(book_id: str) -> bool:
    return bool(book(book_id))


def scenes(book_id: str) -> Dict[str, dict]:
    return book(book_id).get("scenes") or {}


def scene_tags(book_id: str, page_no: int) -> List[str]:
    return list((scenes(book_id).get(str(page_no)) or {}).get("tags") or [])


def hotspots(book_id: str, page_no: int) -> List[dict]:
    return list((scenes(book_id).get(str(page_no)) or {}).get("hotspots") or [])


def page_payload(book_id: str, page_no: int) -> dict:
    """注入到 /api/book/<id>/artifacts 的每页附加字段。"""
    if not has_book(book_id):
        return {}
    sc = scenes(book_id).get(str(page_no)) or {}
    marks = []
    for word, meta in (book(book_id).get("text_marks") or {}).items():
        if int(meta.get("page", 0)) == int(page_no):
            marks.append({"word": word, "bbox": meta.get("bbox"),
                          "note": meta.get("note", "")})
    return {"scene_tags": list(sc.get("tags") or []),
            "hotspots": list(sc.get("hotspots") or []),
            "text_marks": marks,
            "scene_caption": sc.get("caption_zh", "")}


def find_scene(book_id: str, query: str) -> Optional[int]:
    """中文/英文视觉短语 -> 最相关的页码。

    两轮匹配：先拿完整短语（保留"的画面"）精确命中主页，例如
    "机器人的画面" -> 13（不会被只有 "机器人" 标签的第 7 页抢走）；
    再退一步去掉"的画面"精确匹配，兜住 "电影海报的画面" / "歌舞片的画面"。
    未登记的书或没命中的词返回 None，交给原 OCR 文本检索。
    """
    data = scenes(book_id)
    if not data:
        return None
    raw = str(query or "").strip()
    q = _LEAD.sub("", raw).strip()
    for candidate in (q, _TAIL.sub("", q).strip()):
        nq = _norm(candidate)
        if not nq:
            continue
        for page, sc in sorted(data.items(), key=lambda kv: int(kv[0])):
            for tag in (sc.get("tags") or []):
                if _norm(tag) == nq:
                    return int(page)
    # 仍没命中：允许 tag 是 query 的子串（"哪里有爆米花" -> 爆米花）
    nq = _norm(_TAIL.sub("", q).strip())
    if nq:
        best = None
        for page, sc in sorted(data.items(), key=lambda kv: int(kv[0])):
            for tag in (sc.get("tags") or []):
                nt = _norm(tag)
                if nt and (nt in nq or nq in nt):
                    score = len(nt) if nt in nq else len(nq)
                    if best is None or score > best[0]:
                        best = (score, int(page))
        if best:
            return best[1]
    return None


def lookup_text(book_id: str, word: str) -> Optional[dict]:
    """画面文字（含招牌字）-> {word, page, bbox, note}。"""
    marks = book(book_id).get("text_marks") or {}
    nw = _norm(word)
    if not nw:
        return None
    for key, meta in marks.items():
        if _norm(key) == nw:
            return {"word": key, "page": int(meta.get("page", 0)),
                    "bbox": meta.get("bbox"), "note": meta.get("note", "")}
    # 词干兜底：snore -> snoring、karate -> KARATE
    for key, meta in marks.items():
        nk = _norm(key)
        if len(nw) >= 4 and (nw in nk or nk in nw):
            return {"word": key, "page": int(meta.get("page", 0)),
                    "bbox": meta.get("bbox"), "note": meta.get("note", "")}
    return None


def demo_answer(book_id: str, question: str,
                lang: str = "") -> Optional[dict]:
    """脚本固定问句 -> {answer, page, lang}；未登记返回 None 走通用 RAG。

    每条问答在 scene_index.json 里同时登记 answer_zh / answer_en，
    lang 由「用户原话」判定后传入：中文问中文答、英文问英文答；同一个语义
    换成另一种语言问（"他们为什么生气" vs "Why are they angry?"）也命中同一条。
    """
    qa = book(book_id).get("qa") or {}
    nq = _norm(question)
    if not nq:
        return None
    for key, val in qa.items():
        # 脚本原句 + 预设里登记的中英同义问法（"哪部电影" -> "Which film?"）
        candidates = [key] + list(val.get("aliases") or [])
        if any(_norm(c) == nq for c in candidates):
            want = lang if lang in ("zh", "en") else val.get("lang", "en")
            ans = ((val.get("answer_zh") if want == "zh"
                    else val.get("answer_en"))
                   or val.get("answer", ""))
            return {"answer": ans, "page": int(val.get("page", 0)),
                    "lang": want}
    return None


def demo_steps(book_id: str) -> List[dict]:
    return list(book(book_id).get("demo") or [])


def all_text_marks(book_id: str) -> Dict[str, Any]:
    return dict(book(book_id).get("text_marks") or {})
