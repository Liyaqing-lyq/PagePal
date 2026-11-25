#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""企业赛演示脚本验收（中英文两本绘本各 50 步）。

data/scene_index.json 里每本书的 demo 是验收清单（50 步 + [点击] 子步
+ 语音解析复核，其中 15 个必选项）。逐条验证：

    voice      找 Node 直调 VoiceControl.parseCommand 判意图
    scene      找 scene_index.find_scene 判跳转页码
    text/hl    找 scene_index.lookup_text + 后端注入的 text_marks 判页码/坐标
    click      找该页 hotspots 里是否有这个物体、bbox 是否合法
    qa         找离线标准答案 + 出处页，并实调 qa.answer 确认走兜底
    静态接线    read.html / voice_control.js / book_artifacts 是否都接上
    --http     带演示口令实测运行中的 /api/book/<id>/artifacts 与 /api/qa/stream

用法：
    python -m scripts.verify_cinema_demo                       # 英文书
    python -m scripts.verify_cinema_demo --book book_e317cdf3_redraw
    python -m scripts.verify_cinema_demo --all --http          # 两本全量 + 线上接口
"""

import argparse
import hashlib
import json
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.services import scene_index as si  # noqa: E402

DEFAULT_BOOK = "cinema"
INDEX = ROOT / "data" / "scene_index.json"
JS = ROOT / "frontend" / "static" / "voice_control.js"
READ = ROOT / "frontend" / "static" / "read.html"


def _books():
    data = json.loads(INDEX.read_text(encoding="utf-8"))
    return list((data.get("books") or {}).keys())


def _voice_parse(texts):
    """一次性把全部语音文本交给 Node 的纯函数解析。"""
    js = (
        'const V = require(' + json.dumps(str(JS).replace("\\", "/")) + ');\n'
        'const cases = ' + json.dumps(texts, ensure_ascii=False) + ';\n'
        'console.log(JSON.stringify(cases.map(t => V.parseCommand(t))));\n'
    )
    tmp = ROOT / ".verify_voice.js"
    tmp.write_text(js, encoding="utf-8")
    try:
        r = subprocess.run(["node", str(tmp)], capture_output=True,
                           text=True, encoding="utf-8", timeout=60)
        if r.returncode != 0:
            raise RuntimeError("node 执行失败: " + (r.stderr or "")[-300:])
        return json.loads(r.stdout.strip().splitlines()[-1])
    finally:
        tmp.unlink(missing_ok=True)


def _preset_match(book, steps):
    """把整本演示脚本交给 Node 的预设白名单匹配器，验证「按 50 条做识别」。"""
    js = (
        'const V = require(' + json.dumps(str(JS).replace("\\", "/")) + ');\n'
        'const bid = ' + json.dumps(book) + ';\n'
        'const cases = ' + json.dumps([s["text"] for s in steps],
                                     ensure_ascii=False) + ';\n'
        'console.log(JSON.stringify(cases.map(function(t){\n'
        '  var m = V.matchPreset(t, bid);\n'
        '  return m ? {type:m.preset.type, no:m.preset.no, lang:m.lang,\n'
        '              answer:m.answer} : null;\n'
        '})));\n'
    )
    tmp = ROOT / ".verify_preset.js"
    tmp.write_text(js, encoding="utf-8")
    try:
        r = subprocess.run(["node", str(tmp)], capture_output=True,
                           text=True, encoding="utf-8", timeout=60)
        if r.returncode != 0:
            raise RuntimeError("node 执行失败: " + (r.stderr or "")[-300:])
        return json.loads(r.stdout.strip().splitlines()[-1])
    finally:
        tmp.unlink(missing_ok=True)


def _expect_preset_type(st):
    """演示步骤的 kind/expect 应对应到预设里的哪个执行类型。"""
    k, e, text = st["kind"], st["expect"], st["text"]
    if k == "voice":
        return e
    if k == "scene":
        return "find"
    if k == "text":
        return "find_text"
    if k == "highlight":
        return "highlight_last" if "这句话" in text else "highlight"
    if k == "qa":
        return "ask"
    if k == "click":
        return "click"
    return ""


def _gate_headers():
    pw = ""
    env = ROOT / ".env"
    if env.is_file():
        for line in env.read_text(encoding="utf-8").splitlines():
            m = re.match(r"\s*DEMO_PASSWORD\s*=\s*(.*)", line)
            if m:
                pw = m.group(1).strip().strip('"').strip("'")
    return {"Cookie": "pp_gate=" + hashlib.sha256(("pp:" + pw).encode()).hexdigest()}


def _http_checks(book):
    """实测运行中服务：需要后端已重启到含两本书 scene_index 的版本。"""
    headers = _gate_headers()
    out = []
    base = "http://127.0.0.1:8300"

    req = urllib.request.Request(
        f"{base}/api/book/{book}/artifacts", headers=headers)
    d = json.loads(urllib.request.urlopen(req, timeout=10).read())
    pages = {p["page_no"]: p for p in d.get("pages", [])}
    scenes = si.scenes(book)
    out.append((f"artifacts 页数 {len(scenes)}", len(pages) == len(scenes)))
    tagged = next((int(k) for k, v in scenes.items() if v.get("tags")), None)
    out.append(("注入 scene_tags",
                bool(tagged and pages.get(tagged, {}).get("scene_tags"))))
    marks = si.all_text_marks(book)
    if marks:
        w, meta = next(iter(marks.items()))
        out.append((f"注入文字 {w}", any(
            m["word"] == w for m in pages.get(int(meta["page"]), {}).get("text_marks", []))))
    hot_page = next((int(k) for k, v in scenes.items() if v.get("hotspots")), None)
    out.append(("注入热点", bool(hot_page and pages.get(hot_page, {}).get("hotspots"))))
    any_page = next(iter(pages.values()), {})
    out.append(("注入原页尺寸供重叠层对齐",
                bool(any_page.get("page_w")) and bool(any_page.get("page_h"))))

    qstep = next((s for s in si.demo_steps(book) if s["kind"] == "qa"), None)
    if qstep:
        body = json.dumps({"book_id": book, "question": qstep["text"],
                           "session_id": "demo_verify"}).encode()
        req = urllib.request.Request(
            f"{base}/api/qa/stream", data=body,
            headers={**headers, "Content-Type": "application/json"})
        sse = urllib.request.urlopen(req, timeout=25).read().decode("utf-8", "ignore")
        hit = si.demo_answer(book, qstep["text"]) or {}
        out.append(("qa/stream 返回答案", '"stage": "answer"' in sse
                    or '"stage":"answer"' in sse))
        if hit.get("answer"):
            probe = hit["answer"][:8]
            out.append(("qa/stream 命中离线标准答案", probe in sse))
        out.append((f"qa/stream 证据页 = {qstep['expect']}",
                    f'"page_no": {qstep["expect"]}' in sse
                    or f'"page_no":{qstep["expect"]}' in sse))
    return out


def _wiring():
    read_src = READ.read_text(encoding="utf-8")
    js_src = JS.read_text(encoding="utf-8")
    app_src = (ROOT / "backend" / "app.py").read_text(encoding="utf-8")
    qa_src = (ROOT / "backend" / "agents" / "interaction" / "qa.py").read_text(encoding="utf-8")
    return [
        ("read.html 定义 findText/highlightText", "function findText(" in read_src
         and "function highlightText(" in read_src),
        ("read.html 定义 paintHotspots/activateHotspot", "function paintHotspots(" in read_src
         and "function activateHotspot(" in read_src),
        ("read.html 定义 stopPlayback", "function stopPlayback(" in read_src),
        ("read.html 记住上次查找的词（高亮这句话）", "lastWord" in read_src
         and "q = q || lastWord" in read_src),
        ("read.html 挂载 findText/highlightText/stop", all(
            k in read_src for k in ("findText: (kw)", "highlightText: (kw)",
                                    "stop: () => stopPlayback()"))),
        ("voice_control.js 处理新意图", all(
            k in js_src for k in ('case "find_text":', 'case "highlight":',
                                  'case "highlight_last":', 'case "stop":'))),
        ("book_artifacts 注入 scene_index", "scene_index" in app_src),
        ("book_artifacts 注入原页尺寸 page_w/page_h", 'rec["page_w"]' in app_src),
        ("read.html 按原页比例对齐热点/高亮层", "pg.page_w" in read_src),
        ("qa.answer 按用户原话接入离线答案", "demo_answer" in qa_src
         and "original" in qa_src),
        # ---- 语音预设白名单（本轮新增）----
        ("预设白名单数据两本齐全", (ROOT / "data" / "voice_presets.json").is_file()
         and (ROOT / "frontend" / "static" / "voice_presets.js").is_file()),
        ("read.html 引入预设数据并按书查表", "/static/voice_presets.js" in read_src
         and "getBookId:" in read_src),
        ("voice_control.js 实现预设容错匹配", "function matchPreset(" in js_src
         and "PRESET_THRESHOLD" in js_src),
        ("voice_control.js 答案按提问语种选", "answer_zh" in js_src
         and "answer_en" in js_src and "langOf(raw)" in js_src),
        ("qa.py 把提问语种传给离线答案", "demo_answer(book_id, original, lang)" in qa_src),
    ]


def verify(book, with_http=False):
    steps = si.demo_steps(book)
    if not steps:
        raise SystemExit(f"scene_index.json 里没有 {book} 的 demo 清单")

    voice_texts = [s["text"] for s in steps if s["kind"] == "voice"]
    parsed = _voice_parse(voice_texts)
    voice_iter = iter(parsed)
    preset_iter = iter(_preset_match(book, steps))

    from backend.app import book_artifacts
    artifacts = book_artifacts(book)
    art_pages = {p["page_no"]: p for p in artifacts["pages"]}
    from backend.agents.interaction import qa

    fails, rows = [], []
    for st in steps:
        no, kind, expect = st["no"], st["kind"], st["expect"]
        ok, detail = False, ""
        if kind == "voice":
            got = next(voice_iter)
            ok = bool(got and got.get("type") == expect)
            detail = "→ " + (got or {}).get("type", "无")
        elif kind == "scene":
            page = si.find_scene(book, st["text"])
            ok = page == expect
            detail = f"→ 第 {page} 页（期望 {expect}）"
        elif kind in ("text", "highlight"):
            word, want = str(expect).split("@")
            hit = si.lookup_text(book, word)
            page = hit["page"] if hit else None
            injected = any(m["word"] == word
                           for m in art_pages.get(int(want), {}).get("text_marks", []))
            ok = page == int(want) and injected and bool(hit and hit.get("bbox"))
            detail = (f"→ {word} 第 {page} 页 / 注入={injected} / "
                      f"有框={bool(hit and hit.get('bbox'))}")
        elif kind == "click":
            hid, want = str(expect).split("@")
            hs = si.hotspots(book, int(want))
            hit = next((h for h in hs if h.get("id") == hid), None)
            bbox = (hit or {}).get("bbox") or []
            valid = (len(bbox) == 4 and all(0 <= v <= 1 for v in bbox)
                     and bbox[0] < bbox[2] and bbox[1] < bbox[3])
            ok = bool(hit) and valid and bool((hit or {}).get("info"))
            detail = f"→ 第 {want} 页 {hid} 热点"
        elif kind == "qa":
            hit = si.demo_answer(book, st["text"])
            text, evidences = qa.answer(book, st["text"],
                                        lang=(hit or {}).get("lang", "en"),
                                        original=st["text"])
            page = (hit or {}).get("page")
            ok = (page == expect and bool((hit or {}).get("answer"))
                  and (hit or {}).get("answer", "")[:18] in text)
            detail = (f"→ 第 {page} 页 / 答案 {len(text)} 字 / "
                      f"证据 {[s.page_no for s in evidences]}")
        else:
            detail = "未知步骤类型"

        # 每一步同时验证：语音识别结果能在这本 50 步预设白名单里命中，
        # 且问句的答案语种 = 提问语种（中文问中文答 / 英文问英文答）。
        pm = next(preset_iter)
        want_type = _expect_preset_type(st)
        preset_ok = bool(pm and pm.get("type") == want_type)
        if kind == "qa":
            want_lang = "zh" if re.search(r"[\u4e00-\u9fff]", st["text"]) else "en"
            preset_ok = preset_ok and pm.get("lang") == want_lang
            preset_ok = preset_ok and bool(pm.get("answer"))
        if not preset_ok:
            detail += " / 预设未命中或类型·语种不符"
        ok = ok and preset_ok

        if not ok:
            fails.append((no, st["text"], detail))
        rows.append((no, "★" if st.get("required") else " ", kind, st["text"],
                     "PASS" if ok else "FAIL", detail))

    wiring = _wiring()
    title = si.book(book).get("title", book)
    print("=" * 92)
    print(f"《{title}》50 步演示验收  [{book}]   ★ = 必选项")
    print("=" * 92)
    for no, star, kind, text, res, detail in rows:
        print(f"{no:>3} {star} [{kind:<9}] {text[:34]:<34} {res:<4} {detail}")
    print("-" * 92)
    print("静态接线：")
    for name, ok in wiring:
        print(f"  {'PASS' if ok else 'FAIL'}  {name}")
        if not ok:
            fails.append(("-", name, "接线缺失"))
    if with_http:
        print("-" * 92)
        print("运行中服务实测：")
        try:
            for name, ok in _http_checks(book):
                print(f"  {'PASS' if ok else 'FAIL'}  {name}")
                if not ok:
                    fails.append(("-", "HTTP " + name, "接口未返回预期"))
        except Exception as e:
            print(f"  WARN  服务不可用或未重启到新版：{type(e).__name__}: {e}")
            print("        （后端改动需重启 uvicorn 才生效；本次不计入失败）")

    total = len(rows) + len(wiring)
    required = [r for r in rows if r[1] == "★"]
    req_fail = [f for f in fails if any(r[0] == f[0] and r[1] == "★" for r in rows)]
    print("-" * 92)
    print(f"总计 {total} 项，必选 {len(required)} 项，失败 {len(fails)} 项"
          f"（必选失败 {len(req_fail)} 项）")
    for f in fails:
        print("  FAIL", f[0], f[1][:40], f[2])
    return fails, len(rows)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--book", default=DEFAULT_BOOK, choices=_books())
    ap.add_argument("--all", action="store_true", help="验收 scene_index 里全部绘本")
    ap.add_argument("--http", action="store_true", help="额外实测运行中的后端接口")
    args = ap.parse_args()

    books = _books() if args.all else [args.book]
    total_fails, total_rows = 0, 0
    for book in books:
        fails, rows = verify(book, args.http)
        total_fails += len(fails)
        total_rows += rows
        print("")
    if total_fails:
        raise SystemExit(1)
    print(f"全部通过 ✔  {len(books)} 本绘本 / {total_rows} 个验收步骤")


if __name__ == "__main__":
    main()
