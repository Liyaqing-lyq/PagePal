#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""清洗英文绘本里混入的中文幻觉文本与 OCR 乱码。

背景
----
《Kung Fu Charlie》(output/cinema) 是英文绘本，但理解阶段把中文写进了
结构化数据：`vlm_description` / `scene` / `narrative_event` 27 页全是中文，
`segments.json` 的 `vlm_scene` 27 页全是中文，还有一整页 caption 是中文。
这些中文一旦显示在阅读页（或拼进图生视频提示词）就成了"乱码"：
画面上冒出中文句子、页上出现拼音般的重影字。

同时 OCR 把插画上的招牌/装饰字也当成了正文：
"a人" "Chaplin" "ISOORE" "IYONN" "SUPER MAN" "KEARATE CARFU"，
以及连写错字 "Ihope" "won'tbebored" "atthedinnertableforaweek"。

处理
----
1. 结构化描述统一换成纯英文（用该页已有的英文 caption / 台词兜底）；
2. `ocr_text` 丢掉碎片行、修正常见连写，保留成句的英文正文；
3. 原页印刷的英文正文不受影响（那是绘本内容，不是乱码）。

清洗前自动备份到 <book>/structured_before_clean/，可随时回滚。

用法：
    python -m scripts.clean_english_book --book cinema
"""

import argparse
import json
import re
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")
CJK_PUNCT = re.compile(r"[\u3000-\u303f\uff00-\uffef]")
TAG = re.compile(r"<[^>]{0,60}>")

# 中文整句 caption 的英文替补（按页号）
EN_CAPTION_FIX = {
    16: "The red-haired boy bends down and holds his sore back.",
}

# 中文场景名 -> 英文（只用于展示，不参与生成）
EN_SCENE = {
    "家庭客厅": "living room", "电影院": "cinema", "影院": "cinema",
    "零食柜台": "snack counter", "舞台": "stage", "座位": "seats",
    "家里": "at home", "客厅": "living room", "户外": "outdoors",
}

# 常见中文角色名 -> 英文（英文绘本里出现中文名就是幻觉）
EN_NAME = {
    "小明": "Charlie", "舞台工作人员": "stage hand", "小矮人": "dwarf",
    "小精灵": "elf", "月亮精灵": "moon elf", "公主": "princess",
    "爸爸": "Dad", "妈妈": "Mum", "机器人": "robot",
    "小女孩": "girl", "小男孩": "boy", "女士": "lady", "男士": "man",
}

# 允许出现在 characters / roles 里的真实角色名；OCR 招牌碎片一律不收
ALLOWED_NAMES = {
    "Charlie", "Chaplin", "Kuan", "Dad", "Mum", "boy", "girl", "princess",
    "moon elf", "elf", "dwarf", "robot", "stage hand", "lady", "man",
}

# 理解阶段把插画上的招牌字（CARFU / KARATE / ISOORE）当成了人名/地名，
# 拼出 "CARFU stops at the KARATE building" 这种英文幻觉句，也属于乱码。
CAPTION_FIX = [
    (r"\bCARFU\b", "The boy"),
    (r"\bKEARATE\b", "Kung Fu"),
    (r"\bKARATE\b", "kung fu"),
    (r"\bISOORE\b|\bIYONN\b", ""),
    (r"\bSugar points\b", "The girl points"),
]

# OCR 连写错字修正（只在这本英文绘本上出现过的）
FIXES = [
    (r"\bIhope\b", "I hope"),
    (r"\bwon'tbebored\b", "won't be bored"),
    (r"\bat leasthope\b", "at least hope"),
    (r"\batthedinnertableforaweek\b", "at the dinner table for a week"),
    (r"\bcarsthat talk\b", "cars that talk"),
    (r"\bmyfavourite\b", "my favourite"),
    (r"\bknow skarate\b", "knows karate"),
    (r"\batthedinnertable\b", "at the dinner table"),
    (r"cinema\.There", "cinema. There"),
    (r"popcorn,chips,and", "popcorn, chips, and"),
    (r"sugar on ev", "sugar on everything"),
    (r"\beverwatch\b", "ever watch"),
    (r"\b'I\b", "'I "),
]


def strip_tags(s: str) -> str:
    s = re.sub(r"<SFX>.*?</SFX>", " ", s or "", flags=re.S)
    s = TAG.sub(" ", s)
    return re.sub(r"\s{2,}", " ", s).strip()


def english(s: str) -> str:
    """只留英文句子：汉字与中文标点一律剔除，剩下的若不成词就返回空。

    中文描述被剔除汉字后常常只剩 '， 。' 这种纯标点垃圾，直接留给前端
    会显示成一行莫名其妙的符号，所以必须判断"还有没有真正的英文单词"。
    """
    s = strip_tags(s)
    s = CJK_PUNCT.sub(" ", CJK.sub(" ", s))
    s = re.sub(r"\s{2,}", " ", s).strip(" ,.;:-‘’'")
    return s if re.search(r"[A-Za-z]{2,}", s) else ""


def clean_ocr_en(text: str) -> str:
    """丢掉 OCR 碎片（招牌字、装饰字、孤立大写词），修正常见连写。"""
    lines = [x.strip() for x in str(text or "").splitlines() if x.strip()]
    kept = []
    for ln in lines:
        if CJK.search(ln):                       # "a人" 这类中英混排噪声
            continue
        if re.fullmatch(r"[A-Z]{1,14}", ln):    # POPCORN / ISOORE / KEARATE / CARFU
            continue
        if re.fullmatch(r"[A-Za-z'’\-]{1,15}", ln) and " " not in ln:
            continue                             # Chaplin / Sugar 等招牌单字
        if len(ln) < 4:
            continue
        for pat, rep in FIXES:
            ln = re.sub(pat, rep, ln)
        ln = re.sub(r"([,;:!?])(?=[A-Za-z])", r"\1 ", ln)
        kept.append(ln)
    return "\n".join(kept).strip()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--book", default="cinema")
    args = ap.parse_args()

    book = ROOT / "output" / args.book
    st = book / "structured"
    if not st.exists():
        raise SystemExit(f"找不到结构化目录：{st}")

    backup = book / "structured_before_clean"
    if not backup.exists():
        shutil.copytree(st, backup)
        print(f"[{args.book}] 已备份原始结构化数据 -> {backup.name}/")

    # ---- 1) 段级索引：caption / vlm_scene 全部收敛成英文 ----
    seg_path = st / "segments.json"
    segs = json.loads(seg_path.read_text(encoding="utf-8"))
    en_caps = {}
    for s in segs:
        no = int(s.get("page_no") or 0)
        cap = strip_tags(s.get("caption") or "")
        if CJK.search(cap):
            cap = EN_CAPTION_FIX.get(no) or english(
                (s.get("asr_transcript") or "") + " " + cap)
        cap = english(cap)
        for pat, rep in CAPTION_FIX:
            cap = re.sub(pat, rep, cap)
        cap = re.sub(r"\s{2,}", " ", cap).strip(" ,.;:-")
        if not cap and s.get("asr_transcript"):
            cap = english(s["asr_transcript"])
        en_caps[no] = cap
        s["caption"] = cap
        # 中文 vlm_scene 会污染英文检索索引（qa.py 明确要求英文 caption 无汉字）
        v = english(s.get("vlm_scene") or "")
        s["vlm_scene"] = v or cap
        # roles 里的中文角色名（"小男孩"/"月亮精灵"）也是乱码来源
        if isinstance(s.get("roles"), list):
            roles = []
            for r in s["roles"]:
                if not isinstance(r, str):
                    continue
                en = EN_NAME.get(r, english(r))
                if en in ALLOWED_NAMES:
                    roles.append(en)
            s["roles"] = roles
    seg_path.write_text(json.dumps(segs, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[{args.book}] segments.json：{len(segs)} 段已收敛为纯英文")

    # ---- 2) 逐页：中文描述换英文、OCR 碎片清掉 ----
    changed = 0
    for f in sorted(st.glob("page_*.json")):
        d = json.loads(f.read_text(encoding="utf-8"))
        no = int(d.get("page_no") or 0)
        cap = en_caps.get(no, "")
        for k in ("vlm_description", "narrative_event"):
            if d.get(k) and CJK.search(str(d[k])):
                d[k] = cap
                changed += 1
        if d.get("scene") and CJK.search(str(d["scene"])):
            d["scene"] = EN_SCENE.get(str(d["scene"]), cap or "indoor scene")
        if d.get("emotion") and CJK.search(str(d["emotion"])):
            d["emotion"] = ""
        if d.get("age_fit"):
            d["age_fit"] = ""
        names = []
        for n in d.get("characters") or []:
            if not isinstance(n, str):
                continue
            en = EN_NAME.get(n, english(n))
            if en in ALLOWED_NAMES and en not in names:
                names.append(en)
        d["characters"] = names
        for r in d.get("image_regions") or []:
            if isinstance(r, dict) and r.get("name"):
                nm = str(r["name"])
                if CJK.search(nm):
                    nm = EN_NAME.get(nm, english(nm))
                # 招牌碎片（ISOORE / CARFU）不该成为可点读的角色标签
                r["name"] = nm if nm in ALLOWED_NAMES else ""
        # OCR 框里的碎片文本（"a人" / "ISOORE" / 单字招牌）会让「找一找」
        # 高亮出一堆乱码，直接清空文本但保留 bbox（框仍可用于原页定位）
        for b in d.get("ocr_blocks") or []:
            if not isinstance(b, dict):
                continue
            t = str(b.get("text") or "").strip()
            if (CJK.search(t) or re.fullmatch(r"[A-Z\s]{1,14}", t)
                    or (len(t) < 4 and " " not in t)):
                b["text"] = ""
        if d.get("ocr_text"):
            d["ocr_text"] = clean_ocr_en(d["ocr_text"])
        f.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[{args.book}] page_*.json：清理 {changed} 处中文描述、"
          f"27 页 OCR 碎片与角色名")

    # ---- 3) 视觉圣经 / 角色卡里的中文角色名 ----
    for rel in ("bible.json", "cards/cards.json"):
        p = book / rel
        if not p.exists():
            continue
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        def conv(o):
            if isinstance(o, dict):
                return {k: conv(v) for k, v in o.items()}
            if isinstance(o, list):
                return [conv(v) for v in o]
            if isinstance(o, str) and CJK.search(o):
                for cn, en in EN_NAME.items():
                    o = o.replace(cn, en)
                return CJK.sub(" ", o).strip()
            return o
        p.write_text(json.dumps(conv(d), ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"[{args.book}] {rel}：中文名/描述已转英文")

    # ---- 4) 复核 ----
    left = []
    for f in sorted(st.glob("*.json")):
        d = json.loads(f.read_text(encoding="utf-8"))
        s = json.dumps(d, ensure_ascii=False)
        if CJK.search(s):
            left.append(f.name)
    print(f"[{args.book}] 复核：仍含汉字的文件 {left or '无'}")


if __name__ == "__main__":
    main()
