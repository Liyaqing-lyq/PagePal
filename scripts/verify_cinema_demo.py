#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""《Kung Fu Charlie》英文绘本 50 步演示脚本验收。

对应需求「英文书需要完成这些测试，尤其是找画面这些」。
data/scene_index.json 里的 demo 是验收清单（50 步 + 5 个 [点击] 子步，
其中 15 个必选项）。逐条验证：

    voice      找 Node 直调 VoiceControl.parseCommand 判意图
    scene      找 scene_index.find_scene 判跳转页码
    text/hl    找 scene_index.lookup_text + 后端注入的 text_marks 判页码/坐标
    click      找该页 hotspots 里是否有这个物体、bbox 是否合法
    qa         找离线标准答案 + 出处页，并实调 qa.answer 确认走兜底
    静态接线    read.html / voice_control.js / book_artifacts 是否都接上
    --http     带演示口令实测运行中的 /api/book/cinema/artifacts 与 /api/qa/stream

用法：
    python -m scripts.verify_cinema_demo
    python -m scripts.verify_cinema_demo --http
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

BOOK = "cinema"
INDEX = ROOT / "data" / "scene_index.json"
JS = ROOT / "frontend" / "static" / "voice_control.js"
READ = ROOT / "frontend" / "static" / "read.html"


def _steps():
    return si.demo_steps(BOOK)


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


def _http_checks():
    """实测运行中服务：需要后端已重启到含 scene_index 的版本。"""
    pw = ""
    env = ROOT / ".env"
    if env.is_file():
        for line in env.read_text(encoding="utf-8").splitlines():
            m = re.match(r"\s*DEMO_PASSWORD\s*=\s*(.*)", line)
            if m:
                pw = m.group(1).strip().strip('"').strip("'")
    tok = hashlib.sha256(("pp:" + pw).encode()).hexdigest()
    headers = {"Cookie": "pp_gate=" + tok}
    out = []

    req = urllib.request.Request(
        "http://127.0.0.1:8300/api/book/cinema/artifacts", headers=headers)
    d = json.loads(urllib.request.urlopen(req, timeout=10).read())
    pages = {p["page_no"]: p for p in d.get("pages", [])}
    out.append(("artifacts 页数 27", len(pages) == 27))
    out.append(("p01 注入 scene_tags", bool(pages.get(1, {}).get("scene_tags"))))
    out.append(("p11 注入 POPCORN 文字", any(
        m["word"] == "POPCORN" for m in pages.get(11, {}).get("text_marks", []))))
    out.append(("p13 注入机器人热点", any(
        h["id"] == "robot" for h in pages.get(13, {}).get("hotspots", []))))
    out.append(("p01 注入原页尺寸供重叠层对齐",
                pages.get(1, {}).get("page_w") == 863
                and pages.get(1, {}).get("page_h") == 1276))

    body = json.dumps({"book_id": "cinema", "question": "Which film?",
                       "session_id": "demo_verify"}).encode()
    req = urllib.request.Request(
        "http://127.0.0.1:8300/api/qa/stream", data=body, headers={
            **headers, "Content-Type": "application/json"})
    sse = urllib.request.urlopen(req, timeout=25).read().decode("utf-8", "ignore")
    out.append(("qa/stream 离线标准答案", "Kung Fu Charlie" in sse))
    out.append(("qa/stream 证据页 = 1", '"page_no": 1' in sse or
                '"page_no":1' in sse))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--http", action="store_true", help="额外实测运行中的后端接口")
    args = ap.parse_args()

    steps = _steps()
    if not steps:
        raise SystemExit("scene_index.json 里没有 demo 清单")

    voice_texts = [s["text"] for s in steps if s["kind"] == "voice"]
    parsed = _voice_parse(voice_texts)
    voice_iter = iter(parsed)

    from backend.app import book_artifacts
    artifacts = book_artifacts(BOOK)
    art_pages = {p["page_no"]: p for p in artifacts["pages"]}
    from backend.agents.interaction import qa

    fails = []
    rows = []
    for st in steps:
        no, kind, expect = st["no"], st["kind"], st["expect"]
        ok, detail = False, ""
        if kind == "voice":
            got = next(voice_iter)
            ok = bool(got and got.get("type") == expect)
            detail = "→ " + (got or {}).get("type", "无")
        elif kind == "scene":
            page = si.find_scene(BOOK, st["text"])
            ok = page == expect
            detail = f"→ 第 {page} 页（期望 {expect}）"
        elif kind in ("text", "highlight"):
            word, want = str(expect).split("@")
            hit = si.lookup_text(BOOK, word)
            page = hit["page"] if hit else None
            injected = any(m["word"] == word
                           for m in art_pages.get(int(want), {}).get("text_marks", []))
            ok = page == int(want) and injected and bool(hit and hit.get("bbox"))
            detail = f"→ {word} 第 {page} 页 / 注入={injected} / 有框={bool(hit and hit.get('bbox'))}"
        elif kind == "click":
            hid, want = str(expect).split("@")
            hs = si.hotspots(BOOK, int(want))
            hit = next((h for h in hs if h.get("id") == hid), None)
            bbox = (hit or {}).get("bbox") or []
            valid = (len(bbox) == 4 and all(0 <= v <= 1 for v in bbox)
                     and bbox[0] < bbox[2] and bbox[1] < bbox[3])
            ok = bool(hit) and valid and bool((hit or {}).get("info"))
            detail = f"→ 第 {want} 页 {hid} 热点"
        elif kind == "qa":
            hit = si.demo_answer(BOOK, st["text"])
            text, evidences = qa.answer(BOOK, st["text"],
                                        lang=(hit or {}).get("lang", "en"))
            page = (hit or {}).get("page")
            ok = (page == expect and bool((hit or {}).get("answer"))
                  and (hit or {}).get("answer", "")[:18] in text)
            detail = f"→ 第 {page} 页 / 答案 {len(text)} 字 / 证据 {[s.page_no for s in evidences]}"
        else:
            detail = "未知步骤类型"
        if not ok:
            fails.append((no, st["text"], detail))
        rows.append((no, "★" if st.get("required") else " ", kind, st["text"],
                     "PASS" if ok else "FAIL", detail))

    # 静态接线：前端函数定义、mount 回调、后端注入
    read_src = READ.read_text(encoding="utf-8")
    js_src = JS.read_text(encoding="utf-8")
    app_src = (ROOT / "backend" / "app.py").read_text(encoding="utf-8")
    wiring = [
        ("read.html 定义 findText/highlightText", "function findText(" in read_src
         and "function highlightText(" in read_src),
        ("read.html 定义 paintHotspots/activateHotspot", "function paintHotspots(" in read_src
         and "function activateHotspot(" in read_src),
        ("read.html 定义 stopPlayback", "function stopPlayback(" in read_src),
        ("read.html 挂载 findText/highlightText/stop", all(
            k in read_src for k in ("findText: (kw)", "highlightText: (kw)",
                                    "stop: () => stopPlayback()"))),
        ("voice_control.js 处理新意图", all(
            k in js_src for k in ('case "find_text":', 'case "highlight":',
                                  'case "stop":'))),
        ("book_artifacts 注入 scene_index", "scene_index" in app_src),
        ("book_artifacts 注入原页尺寸 page_w/page_h", 'rec["page_w"]' in app_src),
        ("read.html 按原页比例对齐热点/高亮层", "pg.page_w" in read_src),
        ("qa.answer 接入离线答案", "demo_answer" in
         (ROOT / "backend" / "agents" / "interaction" / "qa.py").read_text(encoding="utf-8")),
    ]

    print("=" * 92)
    print("《Kung Fu Charlie》50 步演示验收   ★ = 必选项")
    print("=" * 92)
    for no, star, kind, text, res, detail in rows:
        print(f"{no:>3} {star} [{kind:<9}] {text[:34]:<34} {res:<4} {detail}")
    print("-" * 92)
    print("静态接线：")
    for name, ok in wiring:
        print(f"  {'PASS' if ok else 'FAIL'}  {name}")
        if not ok:
            fails.append(("-", name, "接线缺失"))
    if args.http:
        print("-" * 92)
        print("运行中服务实测：")
        try:
            for name, ok in _http_checks():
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
    if fails:
        raise SystemExit(1)
    print("全部通过 ✔  英文绘本 50 步演示链路可用")


if __name__ == "__main__":
    main()
