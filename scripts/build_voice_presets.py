#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把两本绘本的企业赛 50 步演示脚本编译成「语音预设指令集」。

设计目标（对应用户需求）：
  * 不再让 ASR 自由文本去猜意图；先把「用户可能会说的每句话」预设成白名单，
    识别结果只在这份白名单里做容错最近邻匹配，命中就执行确定性动作 / 答案。
  * 中英文绘本的询问内容都有中文和英文；每条问答同时准备中英双语答案，
    由「提问语种」决定用哪一份回答。
  * 数据源唯一：全部来自 data/scene_index.json 的 demo + qa；本脚本只做编译，
    并负责把双语答案回写进 scene_index.json 供后端 demo_answer 使用。

产出：
  data/voice_presets.json              后端/验收脚本可读
  frontend/static/voice_presets.js    纯前端离线数据（window.VOICE_PRESETS）
"""

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "data" / "scene_index.json"
OUT_JSON = ROOT / "data" / "voice_presets.json"
OUT_JS = ROOT / "frontend" / "static" / "voice_presets.js"

# ---------------------------------------------------------------------------
# 1) 双语答案：qa 里原本只按 lang 给了一份答案，这里补上另一语种。
#    译文保持儿童向口语、与原答案同一事实，不新增剧情。
# ---------------------------------------------------------------------------
MISSING_TRANSLATION = {
    # ---- cinema：英文问句补中文 / 中文问句补英文 ----
    "Which film?": "《功夫查理》！就是墙上电影海报里的那部片子。",
    "Why no musicals?": "因为又唱又跳会让他哭，所以他从来不看歌舞片。",
    "Who is scared?": "小宽害怕了。一出现吓人的画面，他就把脸埋进爸爸怀里。",
    "What is it?": "是一个蓝色机器人！小宽的机器人朋友正好奇谁会买爆米花呢。",
    "Is he braver now?": "是呀！他现在勇敢多了，只稍微捂一下眼睛。",
    "Who is he?": "他是爸爸。他陪着孩子们坐在一起，还拿着零食。",
    "What's the score?": "书里没有写分数，不过查理玩电子游戏玩得可开心啦！",
    "What food is there?": "有爆米花、薯片，还有撒得到处都是的糖！",
    "What is this?": "是爆米花！零食柜台上的红色招牌写着 POPCORN。",
    "Who buys snacks?": "小宽用他们攒下来的钱买了零食。",
    "Who saved it?": "这周小宽和我攒了一些钱，本来是想买新玩具的。",
    "Why buy snacks?": "因为电影开场前吃点零食会很棒呀。",
    "Who is eating?": "查理一边看电影一边吃爆米花。",
    "What can it do?": "那辆汽车会说话——它甚至还会空手道呢！",
    "What sport is it?": "是空手道！汽车停在了写着 KARATE 的那栋楼前。",
    "What do they discuss?": "他们在餐桌上聊了整整一个星期的那部电影。",
    "单词“snore”是什么意思？": (
        '"Snore" means to make a loud noise while sleeping. '
        "In the book, Dad is asleep on the sofa and snoring."
    ),
    "Is Dad awake?": "没有，爸爸在沙发上打呼噜呢，不会来啦。",

    # ---- book_e317cdf3_redraw：中文问句补英文 / 英文问句补中文 ----
    "他们在搭什么？": (
        "They are building a tall block castle, stacking one block at a time — "
        "nine blocks and it still hasn't fallen!"
    ),
    "为什么会晃？": (
        "Huahua put on a little wooden door and Xiaoman a little wooden window, "
        "so the tall castle wobbled three times."
    ),
    "What happened?": "阿嚏！花花打了个喷嚏，积木城堡倒了，积木撒了一地。",
    "为什么倒了？": (
        'Because Huahua let out a big "Achoo!" sneeze that shook '
        "the tall block castle down."
    ),
    "Why are they angry?": (
        "城堡倒了，两个人互相埋怨。花花说是小满的错，"
        "小满说「我又不是故意的！」"
    ),
    "她想念谁？": (
        "Huahua is home alone and misses Xiaoman — she really wants to go out "
        "and play with her."
    ),
    "Where is Xiaoman?": "小满在草地上，看着小虫子，心里盼着花花能来一起玩。",
    "她想和谁玩？": "Xiaoman wants to play with Huahua.",
    "Why is she sad?": (
        "那天是花花的生日，可她不开心，因为她想和小满一起过。"
    ),
    "Who made the card?": "是小满亲手给花花画的生日卡片。",
    "这张卡片送给谁？": (
        "It's for Huahua. Xiaoman finished the birthday card and is a little "
        "worried whether Huahua will like it."
    ),
    "What is the dog carrying?": "黄米团叼着小满给花花画的那张生日卡片。",
    "它叫什么？": (
        "It's called Huangmituan — Huahua's little dog, running to find "
        "Huahua with the birthday card in its mouth."
    ),
    "What did Xiaoman say?": "再次见面时，小满说：「花花，生日快乐！」",
    "花花开心吗？": (
        'Yes! She says "I stopped being angry ages ago," hugs Xiaoman, '
        "and they celebrate her birthday together."
    ),
    "Did they make up?": "和好了。小满道了歉，两人拥抱在一起，一起给花花过生日。",
    "Is it the same castle?": (
        "是的——结尾他们又搭起了同样高高的积木城堡，数到九块，这一次还不倒。"
    ),
    "这句话什么意思？": (
        '"Still not falling" means the block castle is tall and steady — '
        "block after block and it won't topple, echoing the beginning of the book."
    ),
}

# ---------------------------------------------------------------------------
# 2) 「用户可能会说什么」：同一条问答的中英同义问法 + 常见口语/ASR 变体。
#    两种语言的说法都挂在同一个预设上，匹配后按「实际听到的那句」的语种选答案。
# ---------------------------------------------------------------------------
QA_ALIASES = {
    "Which film?": ["which film", "What film is it?", "what film", "which movie",
                    "哪部电影", "是什么电影", "电影叫什么", "海报上是什么电影"],
    "Why no musicals?": ["why no musicals", "Why not musicals?", "为什么没有歌舞片",
                         "为什么不看歌舞片", "为啥不看歌舞片"],
    "Who is scared?": ["who is scared", "Who's scared?", "谁害怕了", "谁被吓到了"],
    "What is it?": ["what is it", "这是什么", "它是什么", "那是什么"],
    "Is he braver now?": ["is he braver now", "他现在勇敢吗", "他变勇敢了吗"],
    "Who is he?": ["who is he", "他是谁", "这个人是谁"],
    "What's the score?": ["what's the score", "what is the score", "得分是多少",
                          "分数是多少"],
    "What food is there?": ["what food is there", "有什么吃的", "有什么零食",
                            "零食区有什么"],
    "What is this?": ["what is this", "这个是什么", "这是什么呀", "爆米花是什么"],
    "Who buys snacks?": ["who buys snacks", "谁买的零食", "谁去买零食"],
    "Who saved it?": ["who saved it", "谁攒的钱", "钱是谁攒的"],
    "Why buy snacks?": ["why buy snacks", "为什么买零食", "为啥要买零食"],
    "Who is eating?": ["who is eating", "谁在吃东西", "谁在吃爆米花"],
    "What can it do?": ["what can it do", "它会做什么", "汽车会干什么"],
    "What sport is it?": ["what sport is it", "是什么运动", "这是什么运动"],
    "What do they discuss?": ["what do they discuss", "他们在聊什么",
                              "晚餐时聊什么"],
    "单词“snore”是什么意思？": ["snore 是什么意思", "snore 什么意思",
                                "What does snore mean?", "what does snore mean"],
    "Is Dad awake?": ["is dad awake", "爸爸醒着吗", "爸爸睡着了吗"],

    "他们在搭什么？": ["他们在搭什么", "他们在搭啥", "What are they building?",
                       "what are they building", "搭的是什么"],
    "为什么会晃？": ["为什么会晃", "城堡为什么晃", "Why is it wobbling?",
                     "why is it wobbling"],
    "What happened?": ["what happened", "发生了什么", "怎么了", "出了什么事"],
    "为什么倒了？": ["为什么倒了", "城堡为什么倒了", "Why did it fall?",
                     "why did it fall down"],
    "Why are they angry?": ["why are they angry", "他们为什么生气",
                            "为什么吵架", "why are they mad"],
    "她想念谁？": ["她想念谁", "花花想念谁", "Who does she miss?",
                   "who does she miss"],
    "Where is Xiaoman?": ["where is xiaoman", "小满在哪里", "小满在哪儿"],
    "她想和谁玩？": ["她想和谁玩", "Who does she want to play with?",
                     "who does she want to play with"],
    "Why is she sad?": ["why is she sad", "她为什么不开心", "花花为什么难过"],
    "Who made the card?": ["who made the card", "卡片是谁画的", "谁做的卡片"],
    "这张卡片送给谁？": ["这张卡片送给谁", "卡片送给谁",
                          "Who is the card for?", "who is the card for"],
    "What is the dog carrying?": ["what is the dog carrying", "小狗叼着什么",
                                  "小狗嘴里是什么"],
    "它叫什么？": ["它叫什么", "小狗叫什么名字", "What is its name?",
                   "what is the dog's name"],
    "What did Xiaoman say?": ["what did xiaoman say", "小满说了什么",
                              "小满说了句什么"],
    "花花开心吗？": ["花花开心吗", "Is Huahua happy?", "is huahua happy"],
    "Did they make up?": ["did they make up", "他们和好了吗", "她们和好了吗"],
    "Is it the same castle?": ["is it the same castle", "是同一个城堡吗",
                               "和开头一样吗"],
    "这句话什么意思？": ["这句话什么意思", "还不倒是什么意思",
                          "What does it mean?", "what does it mean"],
}

# 控播类：把已知说法（含中文谐音误识）全部预设进来
CTRL_PHRASES = {
    "play": ["播放", "开始播放", "播放吧", "放吧", "播吧", "放动画", "请播放",
             "播放动画", "开始放", "波放", "播发", "play", "start", "play it",
             "start playing", "Play"],
    "pause": ["暂停", "暂停一下", "暂停播放", "停一下", "别播了", "先停", "暂定",
              "pause", "pause it", "hold on", "Pause"],
    "resume": ["继续", "继续播放", "接着放", "继续放", "接着播", "continue",
               "resume", "go on", "Continue"],
    "stop": ["结束播放", "停止播放", "结束", "停止", "不看了", "关掉", "退出播放",
             "stop", "end", "finish", "stop playing", "Stop"],
    "replay": ["重播", "从头放", "replay", "play again"],
    "highlight_last": ["高亮这句话", "高亮这句", "高亮那句话", "标亮这句话",
                       "highlight this sentence"],
}

QUOTED = re.compile(r'[“"「『\'](.+?)[”"」』\']')
SCENE_KW = re.compile(r'^(?:找到|找一找|找找|帮我找|寻找|查找|搜)\s*(.+?)\s*$')
CLICK_TXT = re.compile(r'^\[点击\]\s*点击\s*(.+?)\s*\|')


def _unique(seq):
    out = []
    for x in seq:
        x = str(x).strip()
        if x and x not in out:
            out.append(x)
    return out


def _norm(s):
    return re.sub(r"[\s，。！？、；;,.!?~…:：\"'“”‘’()（）\[\]【】|/\\\-]", "",
                  str(s or "")).lower()


def _scene_word(text):
    m = SCENE_KW.match(text)
    return m.group(1).strip() if m else text.strip()


def _base_phrases(text):
    """脚本原句 + 去标点/去问号 + 去常见前后缀的口语变体。"""
    t = text.strip()
    no_punct = re.sub(r"[？?。.!！,，、；;：:]+$", "", t)
    return _unique([t, no_punct, _norm(t),
                    t.replace("的画面", "").strip(),
                    t.replace("找到", "找").strip()])


def _ctrl_phrases(expect, text):
    base = CTRL_PHRASES.get(expect, [])
    return _unique(list(base) + _base_phrases(text))


def _scene_phrases(text, word, en_tags):
    # word 保留脚本原样（与 parseCommand 的 find value 一致，直接喂给 findInBook）；
    # key 去掉「的画面」用于生成更自然的口语说法。
    key = re.sub(r'(?:的画面|画面)$', '', word)
    p = _base_phrases(text) + [
        word, key, "找到" + word, "找一找" + key, "找找" + key,
        "找到" + key, "帮我找" + key, "帮我找一下" + key,
        "show me " + key, "find " + key, "find the " + key,
    ]
    for tag in en_tags:
        if re.search(r"[A-Za-z]", tag):
            p += ["show me the " + tag, "find the " + tag, tag]
    return _unique(p)


def _word_phrases(text, word, kind):
    verbs = (["查找", "搜寻", "搜索", "找到", "查找文字", "找文字"]
             if kind == "text" else ["高亮", "标亮", "高亮文字", "highlight"])
    p = _base_phrases(text) + [word]
    for v in verbs:
        p += [v + word, v + "“" + word + "”", v + '"' + word + '"']
    if kind == "text":
        p += ["find text " + word, "find the word " + word]
    else:
        p += ["highlight " + word]
    return _unique(p)


def _click_phrases(text, hid):
    m = CLICK_TXT.match(text)
    label = m.group(1).strip() if m else hid
    return _unique(_base_phrases(text) + [
        "点击" + label, "点一下" + label, "点" + label,
        "click " + label, "click the " + label, label, hid,
    ])


def _qa_phrases(text):
    return _unique(_base_phrases(text) + list(QA_ALIASES.get(text, [])))


def build():
    data = json.loads(SRC.read_text(encoding="utf-8"))

    # 1) 回写双语答案（幂等）
    changed = 0
    for bid, b in data["books"].items():
        for q, v in (b.get("qa") or {}).items():
            lang = v.get("lang") or "zh"
            other = "en" if lang == "zh" else "zh"
            own = v.get("answer", "")
            alt = MISSING_TRANSLATION.get(q, "")
            zh = own if lang == "zh" else alt
            en = own if lang == "en" else alt
            if not zh or not en:
                raise RuntimeError("缺少双语答案: %s / %s" % (bid, q))
            al = list(QA_ALIASES.get(q, []))
            if (v.get("answer_zh") != zh or v.get("answer_en") != en
                    or v.get("aliases") != al):
                v["answer_zh"], v["answer_en"] = zh, en
                v["aliases"] = al       # 后端 demo_answer 也认这些中英别名
                changed += 1
    if changed:
        SRC.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                       encoding="utf-8")
    print("scene_index.json 双语答案回写:", changed, "条")

    # 2) 编译预设集
    out = {"version": 1, "books": {}}
    for bid, b in data["books"].items():
        scenes = b.get("scenes") or {}
        qa = b.get("qa") or {}
        presets = []
        for step in b.get("demo") or []:
            no, kind, text = str(step.get("no")), step.get("kind"), step.get("text", "")
            exp = step.get("expect")
            p = {"no": no, "kind": kind, "text": text,
                 "required": bool(step.get("required"))}

            if kind == "voice" and exp in ("play", "pause", "resume", "stop",
                                           "replay", "find", "find_text",
                                           "highlight", "highlight_last"):
                p["type"] = exp
                if exp == "find":
                    w = _scene_word(text)
                    p["value"] = w
                    p["phrases"] = _scene_phrases(text, w, [])
                elif exp in ("find_text", "highlight"):
                    m = QUOTED.search(text)
                    w = m.group(1) if m else str(exp).split("@")[0]
                    p["value"] = w
                    p["phrases"] = _word_phrases(text, w, "text" if exp == "find_text" else "highlight")
                else:
                    p["phrases"] = _ctrl_phrases(exp, text)

            elif kind == "scene":
                w = _scene_word(text)
                p["type"] = "find"
                p["value"] = w
                p["page"] = int(exp)
                tags = (scenes.get(str(exp)) or {}).get("tags") or []
                p["phrases"] = _scene_phrases(text, w, tags)

            elif kind in ("text", "highlight"):
                word = str(exp).split("@")[0]
                page = int(str(exp).split("@")[1]) if "@" in str(exp) else None
                p["type"] = "highlight_last" if "这句话" in text else (
                    "find_text" if kind == "text" else "highlight")
                p["value"] = word if p["type"] != "highlight_last" else ""
                if page:
                    p["page"] = page
                p["phrases"] = (_ctrl_phrases("highlight_last", text)
                                if p["type"] == "highlight_last"
                                else _word_phrases(text, word, kind))

            elif kind == "qa":
                hit = qa.get(text)
                if not hit:
                    raise RuntimeError("qa 未登记: %s / %s" % (bid, text))
                p["type"] = "ask"
                p["value"] = text
                p["page"] = int(exp)
                p["answer_zh"] = hit["answer_zh"]
                p["answer_en"] = hit["answer_en"]
                p["phrases"] = _qa_phrases(text)

            elif kind == "click":
                hid = str(exp).split("@")[0]
                page = int(str(exp).split("@")[1]) if "@" in str(exp) else None
                p["type"] = "click"
                p["value"] = hid
                if page:
                    p["page"] = page
                p["phrases"] = _click_phrases(text, hid)
            else:
                raise RuntimeError("未知 demo kind: %s / %s" % (bid, kind))

            p["phrases"] = _unique(p["phrases"])
            presets.append(p)

        out["books"][bid] = {"title": b.get("title", ""),
                             "lang": b.get("lang", ""),
                             "presets": presets}
        print("  %-24s 预设 %d 条（问答 %d）" %
              (bid, len(presets),
               sum(1 for x in presets if x["type"] == "ask")))

    OUT_JSON.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8")
    js = ("/* 由 scripts/build_voice_presets.py 从 50 步演示脚本编译，勿手改。 */\n"
          "(function (root, factory) {\n"
          "  var d = factory();\n"
          "  if (typeof module === 'object' && module.exports) module.exports = d;\n"
          "  else root.VOICE_PRESETS = d;\n"
          "})(typeof self !== 'undefined' ? self : this, function () {\n"
          "  return " + json.dumps(out, ensure_ascii=False) + ";\n"
          "});\n")
    OUT_JS.write_text(js, encoding="utf-8")
    print("写出:", OUT_JSON.relative_to(ROOT), "/", OUT_JS.relative_to(ROOT))
    print("总计:", sum(len(v["presets"]) for v in out["books"].values()), "条预设")


if __name__ == "__main__":
    build()
