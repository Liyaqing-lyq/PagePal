"""服务入口：uvicorn backend.app:app --host 0.0.0.0 --port 5000
对外暴露的接口与旧版（story_tts_server）保持路径兼容，前端无感迁移。"""

import asyncio
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from typing import Optional
from urllib.parse import quote

from fastapi import FastAPI, UploadFile, File, Form, HTTPException, Request
from fastapi.responses import StreamingResponse, FileResponse, JSONResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.base import BaseHTTPMiddleware

from backend import config
from backend.orchestrator.trace import TraceBus, get_bus
from backend.storage.store import Store
from backend.schemas import QARecord

app = FastAPI(title="PagePal", version="0.1.0")
store = Store(config.DATA_DIR)

_FRONTEND = Path(__file__).parent.parent / "frontend" / "static"
app.mount("/static", StaticFiles(directory=str(_FRONTEND)), name="static")

# ---------------- 演示口令门（公开链接防刷额度） ----------------
# .env 里设置 DEMO_PASSWORD 后启用；本地开发不设即无感。
# 陌生人打开链接先看到一张童趣口令页，输对口令种 HttpOnly Cookie 才放行。

DEMO_PASSWORD = (os.environ.get("DEMO_PASSWORD") or "").strip()


def _gate_token() -> str:
    """Cookie 里存口令的哈希，不存明文。"""
    return hashlib.sha256(("pp:" + DEMO_PASSWORD).encode()).hexdigest()


def _gate_ok(request: Request) -> bool:
    return (not DEMO_PASSWORD) or request.cookies.get("pp_gate") == _gate_token()


_GATE_HTML = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>PagePal · 请输入演示口令</title>
<style>
  * { margin: 0; padding: 0; box-sizing: border-box; }
  body {
    min-height: 100vh; display: flex; align-items: center; justify-content: center;
    font-family: "Yuanti SC", "YouYuan", "PingFang SC", "Microsoft YaHei", sans-serif;
    background: #f6eedb;
    background-image:
      radial-gradient(560px 380px at 8% 12%, rgba(94,151,201,.12), transparent 70%),
      radial-gradient(640px 430px at 94% 20%, rgba(245,195,86,.18), transparent 70%);
  }
  .card {
    width: min(400px, 92vw); text-align: center; padding: 34px 30px 30px;
    background: #fffdf8;
    border: 2.5px dashed #dcc79c; border-width: 2.5px 2px 3px 2px;
    border-radius: 26px 18px 28px 20px / 20px 28px 18px 26px;
    box-shadow: inset 0 2px 0 rgba(255,252,244,.9),
                0 2px 0 rgba(120,90,40,.12),
                0 26px 44px -16px rgba(120,90,40,.3);
    transform: rotate(-1deg);
  }
  img { width: 170px; }
  h1 { font-size: 26px; color: #4b3a28; margin: 8px 0 4px; }
  p  { font-size: 15px; color: #9a8b78; margin-bottom: 18px; line-height: 1.7; }
  input {
    width: 100%; padding: 12px 14px; font-size: 17px; text-align: center;
    border: 2px solid #ead9bd; border-radius: 14px; outline: none;
    background: #fffefb; color: #4b3a28; letter-spacing: 2px;
  }
  input:focus { border-color: #5e97c9; }
  button {
    width: 100%; margin-top: 12px; padding: 12px; font-size: 16px; font-weight: 700;
    color: #fff; background: #5e97c9; border: none; border-radius: 14px; cursor: pointer;
  }
  button:hover { background: #3f79ab; }
  .tip { margin-top: 14px; font-size: 12.5px; color: #b9a98f; }
  .card.shake { animation: shake .4s; }
  @keyframes shake { 0%,100%{transform:rotate(-1deg)} 25%{transform:rotate(-1deg) translateX(-7px)}
                     75%{transform:rotate(-1deg) translateX(7px)} }
  .err { color: #d9776b; font-size: 13.5px; height: 20px; margin-top: 8px; }
</style></head>
<body>
<div class="card" id="card">
  <img src="/static/assets/owl-crayon.png" alt="咕咕">
  <h1>PagePal</h1>
  <p>这里是咕咕的绘本小屋。<br>请输入演示口令，我讲给你听～</p>
  <input id="pw" type="password" placeholder="演示口令" autofocus>
  <div class="err" id="err"></div>
  <button onclick="go()">进入绘本小屋</button>
  <div class="tip">口令找 PagePal 的主人要哦</div>
</div>
<script>
async function go() {
  const card = document.getElementById("card"), err = document.getElementById("err");
  try {
    const r = await fetch("/api/gate", { method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pass: document.getElementById("pw").value }) });
    if (r.ok) { location.href = "/"; return; }
  } catch (e) {}
  err.textContent = "口令不对哦，再想想？";
  card.classList.remove("shake"); void card.offsetWidth; card.classList.add("shake");
}
document.getElementById("pw").addEventListener("keydown", e => { if (e.key === "Enter") go(); });
</script>
</body></html>"""


class DemoGateMiddleware(BaseHTTPMiddleware):
    """没过口令：页面请求给口令页，接口请求给 401。"""

    async def dispatch(self, request, call_next):
        if not DEMO_PASSWORD or _gate_ok(request):
            return await call_next(request)
        p = request.url.path
        if p.startswith("/static") or p.startswith("/favicon") or p == "/api/gate":
            return await call_next(request)     # 口令页要用静态素材，口令提交本身要放行
        if p.startswith("/api/"):
            return JSONResponse({"detail": "请先输入演示口令"}, status_code=401)
        return HTMLResponse(_GATE_HTML, status_code=401)


app.add_middleware(DemoGateMiddleware)


@app.post("/api/gate")
async def gate_submit(request: Request):
    if not DEMO_PASSWORD:
        return {"ok": True}
    try:
        body = await request.json()
    except Exception:
        body = {}
    if (body or {}).get("pass", "").strip() == DEMO_PASSWORD:
        resp = JSONResponse({"ok": True})
        resp.set_cookie("pp_gate", _gate_token(), max_age=7 * 24 * 3600,
                        httponly=True, samesite="lax")
        return resp
    return JSONResponse({"ok": False, "detail": "口令不对"}, status_code=401)


@app.get("/api/gate")
def gate_status(request: Request):
    return {"ok": _gate_ok(request), "required": bool(DEMO_PASSWORD)}


# 导入任务登记（book_id -> 状态），冷链路在后台线程跑，进度走 SSE
_jobs: dict = {}


def _endpoint_ready(url) -> bool:
    """非空、且不含占位符（xxxx / your-）才算已配置。"""
    if not url or "xxxx" in url or "your-" in url:
        return False
    return url.startswith(("http://", "https://", "ws://", "wss://"))


@app.get("/health")
def health():
    return {"status": "ok", "model_endpoints": {
        "llm": _endpoint_ready(config.llm_url),
        "tts": _endpoint_ready(config.tts_api_url),
        "image": _endpoint_ready(config.text2image_url),
        "video": _endpoint_ready(config.image2video_url),
        "asr": _endpoint_ready(config.asr_ws_server_url) or _endpoint_ready(config.asr_url),
    }}


@app.get("/")
def index():
    return FileResponse(_FRONTEND / "dashboard.html")


@app.get("/reader.html")
def reader():
    return FileResponse(_FRONTEND / "reader.html")


@app.get("/read.html")
def read_workspace():
    return FileResponse(_FRONTEND / "read.html")


@app.get("/voice_register.html")
def voice_register():
    return FileResponse(_FRONTEND / "voice_register.html")


# ---------------- 生成产物媒体服务 ----------------

def _safe_output_file(rel_path: str) -> Path:
    """限制只能访问 output 目录内的产物，防路径穿越。"""
    target = (config.OUTPUT_DIR / rel_path).resolve()
    if not str(target).startswith(str(config.OUTPUT_DIR.resolve())):
        raise HTTPException(403, "forbidden path")
    if not target.exists():
        raise HTTPException(404, "file not found")
    return target


@app.get("/api/image/{rel_path:path}")
def serve_image(rel_path: str):
    return FileResponse(str(_safe_output_file(rel_path)))


@app.get("/api/video/{rel_path:path}")
def serve_video(rel_path: str):
    return FileResponse(str(_safe_output_file(rel_path)), media_type="video/mp4")


@app.get("/api/audio/{rel_path:path}")
def serve_audio(rel_path: str):
    return FileResponse(str(_safe_output_file(rel_path)), media_type="audio/wav")


# ---------------- 冷链路 ----------------

@app.post("/api/book/import")
async def import_book(files: list[UploadFile] = File(...)):
    """上传绘本页图或 PDF（按文件名排序即页序），触发冷链路。

    PDF 会在这一层被渲染成 PNG 页图，后面的理解/生成/合成完全不感知 PDF。
    """
    from backend.services import pdf_split

    book_id = f"book_{uuid.uuid4().hex[:8]}"
    page_dir = config.OUTPUT_DIR / book_id / "pages"
    raw_dir = config.OUTPUT_DIR / book_id / "upload"
    page_dir.mkdir(parents=True, exist_ok=True)
    raw_dir.mkdir(parents=True, exist_ok=True)

    saved: list[Path] = []
    pdfs: list[Path] = []
    for f in files:
        name = Path(f.filename or "page.jpg").name
        dst = raw_dir / name
        with open(dst, "wb") as out:
            shutil.copyfileobj(f.file, out)
        if pdf_split.is_pdf(dst):
            pdfs.append(dst)
        else:
            shutil.copyfile(dst, page_dir / name)
            saved.append(page_dir / name)

    if pdfs:
        try:
            saved += pdf_split.split_uploads(pdfs, page_dir)
        except RuntimeError as e:
            raise HTTPException(400, str(e))

    saved = sorted(saved, key=pdf_split.natural_key)
    if not saved:
        raise HTTPException(400, "没有可用的页图：请上传 jpg/png 或 PDF")

    # 封面页只有书名/出版社/水印，做成视频没有信息量，还会让第一屏就是一张
    # 带水印的封面。跳过它并把页图重编成连续文件名，保证 page_no、pages_edit、
    # 段级索引三者始终一一对应（错一位整套时间轴都会歪）。
    if pdfs and config.skip_pdf_cover and len(saved) > 1:
        cover = saved.pop(0)
        try:
            if cover.exists():
                cover.rename(raw_dir / cover.name)   # 封面留档在 upload/，不进流水线
        except OSError:
            pass
        for i, p in enumerate(saved, 1):
            dst = page_dir / f"page{i:03d}{p.suffix or '.png'}"
            if p != dst:
                try:
                    p.rename(dst)
                except OSError:
                    dst = p
            saved[i - 1] = dst

    from backend.orchestrator.pipeline import ColdPipeline
    bus = TraceBus()
    _jobs[book_id] = {"status": "running", "trace_id": bus.run_id, "pages": len(saved)}
    asyncio.get_event_loop().run_in_executor(None, _run_pipeline, book_id, saved, bus)
    return {"book_id": book_id, "pages": len(saved), "trace_id": bus.run_id,
            "from_pdf": len(pdfs)}


def _run_pipeline(book_id, pages, bus: TraceBus):
    from backend.orchestrator.pipeline import ColdPipeline
    try:
        # 先擦水印再进流水线：imagegen 的原画直通优先读 pages_edit/，
        # 这一步不做的话，成片和阅读界面拿到的都是带赛题水印的原页。
        if config.dewatermark_enabled:
            from backend.services import dewatermark
            with bus.step("dewatermark", pages=len(pages)):
                dewatermark.run(
                    config.OUTPUT_DIR / book_id,
                    log=lambda m: bus.emit("dewatermark", "progress", msg=m))
        result = ColdPipeline(bus).run(book_id, pages)
        _jobs[book_id].update(status="ready", result=result)
    except Exception as e:
        _jobs[book_id].update(status="failed", error=str(e)[:300])
        bus.emit("pipeline", "fail", book_id=book_id, error=str(e)[:300])


def _trace_progress(trace_id: str, total: int) -> dict:
    """从编排轨迹反推「现在在第几页、在做什么」。

    以前 pipeline-status 只回 running/ready/failed，12 页的书要跑十几分钟，
    前端除了「处理中…」什么都不显示，看起来就像卡死。这里不改流水线，
    只把已经写进 trace 的事件汇总成人类可读的进度。
    """
    path = config.TRACE_DIR / f"{trace_id}.jsonl"
    rows = []
    try:
        with path.open(encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        rows.append(json.loads(line))
                    except ValueError:
                        pass
    except OSError:
        pass
    if not rows:
        return {"stage": "正在启动…", "idle_s": 0}

    last_ts = max((r.get("ts") or 0) for r in rows)
    idle_s = max(0, int(time.time() - last_ts)) if last_ts else 0

    def ok_count(agent: str) -> int:
        return sum(1 for r in rows if r.get("agent") == agent
                   and r.get("event") == "ok")

    ocr_done = min(ok_count("ocr"), total)
    voice_done = min(ok_count("voice"), total)
    video_done = sum(1 for r in rows if r.get("agent") == "videogen"
                     and "出队完成" in (r.get("msg") or ""))
    submitted = 0
    for r in rows:
        m = re.search(r"已提交\s*(\d+)\s*条", r.get("msg") or "")
        if m:
            submitted = int(m.group(1))

    composing = any(r.get("agent") == "compose" for r in rows)
    in_video = any(r.get("agent") == "videogen" for r in rows)
    in_generate = any(r.get("agent") in ("storyboard", "imagegen", "voice")
                      for r in rows)

    if composing:
        stage = "正在合成成片（最后一步）"
    elif in_video:
        stage = (f"正在生成视频 {video_done}/{submitted or total} 页"
                 f"（已提交 {submitted} 条，出队 {video_done} 条）")
    elif in_generate:
        stage = f"正在生成画面与配音 {voice_done}/{total} 页"
    else:
        stage = f"正在识别画面文字 {ocr_done}/{total} 页"
    return {"stage": stage, "idle_s": idle_s, "events": len(rows)}


@app.get("/api/book/{book_id}/pipeline-status")
def pipeline_status(book_id: str):
    job = _jobs.get(book_id)
    if not job:
        # 服务重启会让内存里的任务表清空，旧页面还在轮询时给个明确说法，
        # 别让它一直转圈或静默 404。
        raise HTTPException(404, "任务已失效（服务重启过或 book_id 不存在）")
    out = dict(job)
    if out.get("status") == "running":
        out.update(_trace_progress(out.get("trace_id", ""), out.get("pages", 0)))
    return out


@app.get("/api/orchestrator/trace")
def trace_stream(trace_id: Optional[str] = None, raw: bool = False):
    """编排轨迹 SSE：前端编排面板实时订阅 Agent 运行状态（创新点⑦）。"""
    if raw:
        return JSONResponse(store.read_trace(trace_id))
    async def gen():
        q: asyncio.Queue = asyncio.Queue()
        get_bus().subscribe(lambda r: q.put_nowait(r))
        while True:
            record = await q.get()
            yield f"data: {json.dumps(record, ensure_ascii=False)}\n\n"
    return StreamingResponse(gen(), media_type="text/event-stream")


@app.get("/api/book/{book_id}/structured")
def structured(book_id: str):
    return store.load_structured(book_id)


@app.get("/api/book/{book_id}/artifacts")
def book_artifacts(book_id: str):
    """阅读工作区数据：每页的旁白文本、成片片段、音轨、原页图与时间轴，
    前端据此做翻页、跟读、点画面提问，不用自己拼路径。"""
    out = config.OUTPUT_DIR / book_id
    if not out.exists():
        raise HTTPException(404, "book not found")
    data = store.load_structured(book_id)
    from backend.index.video_index import get_index
    idx = get_index()
    if book_id not in idx.segments:
        idx._load_from_disk(book_id)
    segs = {s.page_no: s for s in idx.segments.get(book_id, [])}

    def url(kind: str, p: Path) -> str:
        # 原始页图文件名可能带空格与中文，转义后再交给前端
        rel = quote(p.relative_to(config.OUTPUT_DIR).as_posix())
        return f"/api/{kind}/{rel}"

    import re as _re

    def clean_text(s: str) -> str:
        """去掉音效标记等生成期内部记号，压掉多余空行与重复标点。"""
        s = _re.sub(r"<SFX>.*?</SFX>", "", s or "", flags=_re.S)
        s = _re.sub(r"([，。！？、,\.!?])\1+", r"\1", s)
        return _re.sub(r"\n{2,}", "\n", s).strip()

    def clean_scene(s: str) -> str:
        """VL 偶发把整个 JSON 串当描述返回，用朗读净化把描述抠出来。"""
        from backend.services.text_clean import speakable
        return speakable(s).split("\n")[0][:120]

    # 英文绘本：理解阶段偶尔把中文场景描述、招牌碎片写进 caption，
    # 直接显示就是「乱码」。按段级 caption 判语言，英文书统一走展示净化；
    # 中文书 english_only=False，展示逻辑与原来完全一致（零回归）。
    from backend.services.text_clean import clean_display_text, looks_english_book
    en_book = looks_english_book(
        [getattr(s, "caption", "") or "" for s in segs.values()])

    pages = []
    for p in data["pages"]:
        no = int(p["page_no"])
        # 索引里有这本书的段、但这一页没有段 → 成片里没有它（例如补救时跳过封面），
        # 不要让它在翻页列表里占位，否则页数和时间轴会和成片对不上。
        if segs and no not in segs:
            continue
        seg = segs.get(no)
        rec = {
            "page_no": no,
            "text": clean_display_text(
                clean_text(seg.caption) if seg else clean_text(p.get("ocr_text", "")),
                en_book),
            "scene": clean_display_text(clean_scene(p.get("vlm_description", "")),
                                        en_book),
            "characters": [x for x in (clean_display_text(str(c), en_book)
                                       for c in (p.get("characters") or [])) if x],
            "ocr_text": clean_display_text(p.get("ocr_text", ""), en_book),
            "image_path": p.get("image_path", ""),
            "clip": None, "audio": None, "image": None,
            "t_start": seg.t_start if seg else 0.0,
            "t_end": seg.t_end if seg else 0.0,
            # 文字框：前端"高亮""查找"要按它画框，坐标是原图像素、左上角为原点。
            "ocr_blocks": [{"text": clean_display_text(b.get("text", ""), en_book),
                            "bbox": b.get("bbox")}
                           for b in (p.get("ocr_blocks") or []) if b.get("bbox")],
        }
        # 演示场景索引：视觉别名（"找到机器人的画面"）、可点热点、
        # 画面招牌文字（POPCORN / KARATE 不在 OCR 框里）。只给登记过的书加，
        # 其它书返回空字典，展示与检索逻辑零回归。
        from backend.services import scene_index as _scene_index
        rec.update(_scene_index.page_payload(book_id, no))
        # 高亮/查找的框是"原页图"像素坐标，不能用 16:9 裁切后的关键帧；
        # 有去水印版优先给去水印版，画面与框才对得上。
        page_src = out / "pages_edit" / f"page{no:03d}.png"
        if not page_src.exists():
            page_src = out / "pages" / f"page{no:03d}.png"
        rec["page_image"] = url("image", page_src) if page_src.exists() else None
        # 成片 / 逐页片段都打包进 16:9 画布（竖版原页居中、左右虚化背景）。
        # 前端的高亮框、点击热点、点画面识别要按「原书页图比例」复刻 contain
        # 区域才对得准；只用于对齐，不参与也不改动画面像素比例。
        rec["page_w"], rec["page_h"] = 0, 0
        if page_src.exists():
            try:
                from PIL import Image
                with Image.open(page_src) as _pim:
                    rec["page_w"], rec["page_h"] = _pim.size
            except Exception:
                pass
        for sub in ("merged", "clips"):
            cand = out / sub / f"p{no:03d}.mp4"
            if cand.exists():
                rec["clip"] = url("video", cand)
                break
        for ext in ("wav", "mp3"):
            cand = out / "audio" / f"p{no:03d}.{ext}"
            if cand.exists():
                rec["audio"] = url("audio", cand)
                break
        keyframes = sorted((out / "keyframes").glob(f"p{no:03d}*"))
        if keyframes:
            rec["image"] = url("image", keyframes[0])
        else:
            src = Path(p.get("image_path") or "")
            if src.exists():
                try:
                    rec["image"] = url("image", src.resolve())
                except ValueError:
                    rec["image"] = None
        pages.append(rec)

    final = out / "final.mp4"
    bible = data.get("bible") or {}
    return {
        "book_id": book_id,
        "title": str(bible.get("title") or book_id).split("\n")[0][:24],
        "page_count": len(pages),
        "final_video": url("video", final) if final.exists() else None,
        "has_video": bool(pages and any(p["clip"] for p in pages)) or final.exists(),
        "pages": pages,
    }


# ---------------- 热链路 ----------------

def _page_image(book_id: str, page_no: int) -> Optional[str]:
    """取某一页的页面图（相对 output 的路径），用于对话历史里的"证据画面"。"""
    if not book_id or not page_no:
        return None
    page_dir = config.OUTPUT_DIR / book_id / "pages"
    if page_dir.exists():
        files = sorted(p for p in page_dir.iterdir()
                       if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"))
        if 0 < page_no <= len(files):
            return files[page_no - 1].relative_to(config.OUTPUT_DIR).as_posix()
    # 冷链路把原图放在 samples/ 时，收进 output 再暴露，保证历史可回看
    struct = config.OUTPUT_DIR / book_id / "structured" / f"page_{page_no:03d}.json"
    if struct.exists():
        try:
            src = Path(json.loads(struct.read_text(encoding="utf-8")).get("image_path", ""))
            if src.exists():
                page_dir.mkdir(parents=True, exist_ok=True)
                dst = page_dir / f"page_{page_no:03d}{src.suffix.lower()}"
                if not dst.exists():
                    shutil.copyfile(src, dst)
                return dst.relative_to(config.OUTPUT_DIR).as_posix()
        except Exception:
            pass
    return None


@app.post("/api/qa/stream")
async def qa_stream(body: dict):
    """语音问答（SSE）：文本/转写文本进，流式出文本与出处、语音路径。"""
    book_id, question = body.get("book_id"), body.get("question", "")
    session_id = body.get("session_id", "default")

    async def gen():
        t0 = time.time()
        from backend.agents.interaction import query_nlu, qa
        from backend.agents.safety.guard import ContentGuard
        guard = ContentGuard()
        nlu = query_nlu.understand(question)
        # 语言以「用户原始提问」为准（NLU 改写后的 query 可能换过说法），
        # 中文问中文答、英文问英文答，并把 lang 下发前端同步提示语与 TTS。
        lang = qa.lang_of(question)
        yield "data: " + json.dumps(
            {"stage": "nlu", "intent": nlu["intent"], "lang": lang},
            ensure_ascii=False) + "\n\n"

        # original 传的是用户原话：NLU 可能改写 query，演示脚本登记的固定问句
        # 按原话匹配才稳，回答语言也始终以原话为准。
        text, evidences = qa.answer(book_id, nlu["query"], lang=lang,
                                    original=question)
        text = guard.wrap_output(text, lang=lang)
        # 逐句流式下发，前端边收边请求 TTS（首字出声 < 2s 的关键）
        for sentence in _sentences(text):
            yield f"data: {json.dumps({'stage': 'answer', 'text': sentence}, ensure_ascii=False)}\n\n"
        if evidences:
            # 证据载荷先拼成普通字典再序列化：多行 f-string 表达式是 3.12+ 才有的语法，
            # 部署环境的 Python 可能是 3.11，这里显式拆开以免解析失败。
            evidence_payload = {
                "stage": "evidence",
                "segments": [
                    {"segment_id": s.segment_id, "page_no": s.page_no,
                     "t_start": s.t_start, "t_end": s.t_end} for s in evidences
                ],
            }
            yield "data: " + json.dumps(evidence_payload, ensure_ascii=False) + "\n\n"
        # 历史里配"证据画面"：优先用答案自己引用的第一页
        cited = re.search(r"第\s*(\d+)\s*页|\bPage\s*(\d+)\b", text or "", re.I)
        if cited:
            cited_page = int(cited.group(1) or cited.group(2))
        else:
            cited_page = None
        ev_page = cited_page or (evidences[0].page_no if evidences else None)
        ev_img = _page_image(book_id, ev_page) if ev_page else None
        store.append_history(session_id, QARecord(
            session_id=session_id, role="assistant", text=text,
            image_path=ev_img,
            evidences=[s.segment_id for s in evidences]))
        yield f"data: {json.dumps({'stage': 'done', 'cost_ms': int((time.time() - t0) * 1000)}, ensure_ascii=False)}\n\n"

    store.append_history(body.get("session_id", "default"),
                         QARecord(session_id=body.get("session_id", "default"),
                                  role="user", text=question,
                                  audio_path=body.get("audio_path") or None))
    return StreamingResponse(gen(), media_type="text/event-stream")


def _sentences(text: str):
    import re
    parts = re.split(r"(?<=[。！？!?])", text)
    buf = ""
    for p in parts:
        buf += p
        if len(buf) >= 6:
            yield buf.strip()
            buf = ""
    if buf.strip():
        yield buf.strip()


@app.get("/api/qa/history")
def qa_history(session_id: str = "default"):
    """多模态对话历史：文本 + 提问语音 + 证据画面，附可直接播放/查看的 URL。"""
    out = []
    for r in store.load_history(session_id):
        item = r.model_dump()
        item["audio_url"] = f"/api/audio/{quote(r.audio_path)}" if r.audio_path else ""
        item["image_url"] = f"/api/image/{quote(r.image_path)}" if r.image_path else ""
        out.append(item)
    return out


# ---------------- 统一评测接口（对接赛题评测流程） ----------------

@app.post("/api/eval/query")
async def eval_query(body: dict):
    """评测适配器：语音或文本提问进，统一格式出。

    输入（二选一，都给时以 audio 为准）：
      book_id      书 id
      question     文本问题；或
      audio_base64 语音问题（wav/mp3 bytes 的 base64，对应赛题 Query 测试音频）
      with_audio   true 时合成回答语音（默认 false，评测延迟更纯净）
    输出（统一格式）：
      question / answer / evidences[{page_no,t_start,t_end,segment_id}]
      defense（是否走了"书里没讲"降级）/ audio_url / latency_ms
    """
    import base64
    book_id = body.get("book_id", "")
    session_id = body.get("session_id", "eval")
    question = (body.get("question") or "").strip()
    asr_ms = 0

    audio_b64 = body.get("audio_base64") or ""
    if audio_b64 and not question:
        t0 = time.time()
        from backend.services.asr_client import create_asr
        gen = create_asr(config.asr_url, config.asr_api_key, config.asr_model)
        tmp = config.OUTPUT_DIR / "asr_tmp" / f"eval_{uuid.uuid4().hex[:8]}.audio"
        tmp.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_bytes(base64.b64decode(audio_b64))
        question = (gen.transcribe(str(tmp)) if gen else "") or ""
        asr_ms = int((time.time() - t0) * 1000)
        try:
            tmp.unlink()
        except Exception:
            pass
    if not question:
        raise HTTPException(400, "question or audio_base64 required")

    t1 = time.time()
    from backend.agents.interaction import qa as qa_mod
    # 评测接口没有 NLU 改写，语言直接按用户提问判定
    text, evidences = qa_mod.answer(book_id, question, lang=qa_mod.lang_of(question))
    qa_ms = int((time.time() - t1) * 1000)

    audio_url = ""
    if body.get("with_audio"):
        from backend.agents.generation.voice import _edge_tts, _edge_voice, _is_english
        from backend.services.voice_client import create_tts_generator, voice_for_role
        out = config.OUTPUT_DIR / book_id / "history" / session_id / \
            f"a_{int(time.time() * 1000)}.wav"
        out.parent.mkdir(parents=True, exist_ok=True)
        en_text = _is_english(text)
        ok = False
        if _endpoint_ready(config.tts_api_url) and not en_text:
            try:
                gen = create_tts_generator(config.tts_api_url, config.tts_api_key,
                                           config.tts_model)
                ok = bool(gen.with_voice(voice_for_role("narrator"))
                          .infer_text(text, output_file=str(out)))
            except Exception:
                ok = False
        if not ok:
            ok = bool(_edge_tts(text, out, _edge_voice("narrator", text)))
        audio_url = f"/api/audio/{quote(out.relative_to(config.OUTPUT_DIR).as_posix())}" \
            if ok else ""

    store.append_history(session_id, QARecord(
        session_id=session_id, role="user", text=question))
    store.append_history(session_id, QARecord(
        session_id=session_id, role="assistant", text=text,
        image_path=_page_image(book_id, evidences[0].page_no) if evidences else None,
        evidences=[s.segment_id for s in evidences]))

    defense = any(h in text for h in ("没有讲", "没有提到", "书里没有", "没找到",
                                      "没提到", "没说"))
    return {
        "question": question,
        "answer": text,
        "evidences": [{"page_no": s.page_no, "t_start": s.t_start,
                       "t_end": s.t_end, "segment_id": s.segment_id}
                      for s in evidences],
        "defense": defense,
        "audio_url": audio_url,
        "latency": {"asr_ms": asr_ms, "qa_ms": qa_ms, "total_ms": asr_ms + qa_ms},
    }


@app.post("/api/touch/regions")
def touch_regions(body: dict):
    """本页"可以点什么"：返回带名字的候选区域，用于阅读页热区提示。
    结果走 touch 模块的缓存，翻页来回切不会重复调模型。"""
    from backend.agents.interaction.touch import _detect_regions
    try:
        regions = _detect_regions(body.get("image_path", "")) or []
    except Exception:
        regions = []
    return {"regions": [{"bbox": r.get("bbox"), "name": r.get("name", ""),
                         "confidence": r.get("confidence", 0.0)}
                        for r in regions if r.get("name")]}


@app.post("/api/asr")
async def asr(request: Request, book_id: str = "", session_id: str = "reader"):
    """语音识别：接收浏览器录的一小段音频，返回文字。

    优先级：云端 ASR（SenseVoice）→ 失败返回空串，前端仍可用浏览器识别兜底。
    传了 book_id 时把这段语音**留档**到 output/<book>/history/<session>/，
    多模态对话历史才回听得到（checklist 要求含语音与图片）。
    """
    from backend.services.asr_client import create_asr
    gen = create_asr(config.asr_url, config.asr_api_key, config.asr_model)
    if gen is None:
        return {"text": "", "source": "unconfigured"}
    body = await request.body()
    if not body:
        return {"text": "", "source": "empty"}
    tmp_dir = config.OUTPUT_DIR / "asr_tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    raw = tmp_dir / f"{uuid.uuid4().hex[:10]}.audio"
    raw.write_bytes(body)
    text = gen.transcribe(str(raw))

    rel_audio = ""
    if book_id:
        try:
            from backend.services.media import ffmpeg_exe, ffmpeg_available
            dst_dir = config.OUTPUT_DIR / book_id / "history" / (session_id or "reader")
            dst_dir.mkdir(parents=True, exist_ok=True)
            dst = dst_dir / f"q_{int(time.time() * 1000)}.wav"
            if ffmpeg_available():
                subprocess.run([ffmpeg_exe(), "-y", "-i", str(raw), "-ar", "16000",
                                "-ac", "1", str(dst)], check=True,
                               capture_output=True, timeout=60)
            else:
                shutil.copyfile(raw, dst)
            rel_audio = dst.relative_to(config.OUTPUT_DIR).as_posix()
        except Exception as e:
            print(f"[asr] 语音留档失败: {e}")
    try:
        raw.unlink()
    except Exception:
        pass
    return {"text": text or "", "source": "cloud", "audio_path": rel_audio}


@app.post("/api/touch/identify")
def touch_identify(body: dict):
    from backend.agents.interaction.touch import identify
    result = identify(body["book_id"], int(body.get("page_no", 0)),
                      body["image_path"], float(body["x"]), float(body["y"]),
                      body.get("time_s"))
    return result.model_dump()


@app.get("/api/guide/next")
def guide_next(book_id: str, page_no: int):
    from backend.agents.interaction.guide import page_hook
    from backend.agents.understanding import storybook
    bible = storybook.load(book_id)
    pages = store.load_structured(book_id).get("pages", [])
    page = next((p for p in pages if p.get("page_no") == page_no), None)
    if not page:
        raise HTTPException(404, "page not found")
    from backend.schemas import PageData
    return page_hook(bible, PageData(**page))


@app.get("/api/guide/quiz")
def guide_quiz(book_id: str, n: int = 4):
    from backend.agents.interaction.guide import quiz
    pages_raw = store.load_structured(book_id).get("pages", [])
    from backend.schemas import PageData
    from backend.agents.understanding import storybook
    return {"quiz": quiz(storybook.load(book_id),
                         [PageData(**p) for p in pages_raw], n)}


@app.post("/api/guide/respond")
def guide_respond(body: dict):
    """孩子回答伴读提问后给鼓励式反馈（不判对错，只夸思考角度）。"""
    from backend.agents.interaction.guide import encourage
    answer = (body.get("answer") or "").strip()
    if not answer:
        raise HTTPException(400, "empty answer")
    return {"feedback": encourage(body.get("question", ""), answer)}


# ---------------- 兼容旧接口 ----------------

@app.get("/api/bookshelf")
def bookshelf():
    """书架：每次都从磁盘重读，并把 output/<book_id>/final.mp4 的最新版成片挂上去。

    成片重跑后不必再手改 bookshelf.json——这里按文件 mtime/size 实时对齐，
    URL 带 mtime 作版本号，浏览器不会拿旧缓存的电影。
    """
    shelf = store.bookshelf()
    books = shelf.get("books", []) if isinstance(shelf, dict) else shelf
    for b in books:
        bid = b.get("book_id") or b.get("id")
        if not bid:
            continue
        final = config.OUTPUT_DIR / bid / "final.mp4"
        if not final.is_file():
            continue
        st = final.stat()
        rel = f"{bid}/final.mp4"
        b["final_video"] = f"/api/video/{quote(rel)}?v={int(st.st_mtime)}"
        b["final_video_rel"] = rel
        b["final_video_size_mb"] = round(st.st_size / 1048576, 2)
        b["video_updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st.st_mtime))
        anim = b.get("animation")
        if isinstance(anim, dict):
            anim["final_video"] = rel
    return shelf


@app.post("/api/voice/register")
async def voice_register(file: UploadFile = File(...), name: str = Form("家长"),
                         transcript: str = Form("")):
    """家长录一段声音注册伴读音色（创新点⑩）：上传参考音频换回音色 uri，
    uri 存进 data/voices.json，后续冷链路的旁白自动用这个音色。"""
    if not _endpoint_ready(config.voice_clone_tts_api_url):
        raise HTTPException(503, "音色注册服务未配置")
    voice_dir = config.DATA_DIR / "voices"
    voice_dir.mkdir(parents=True, exist_ok=True)
    src = voice_dir / f"{uuid.uuid4().hex[:10]}_{Path(file.filename or 'voice.wav').name}"
    with open(src, "wb") as f:
        shutil.copyfileobj(file.file, f)

    # 浏览器 MediaRecorder 录出来是 webm/ogg，平台克隆接口只认 wav/mp3/pcm/opus
    # （实测 HTTP 400 code=20082）。统一先用 ffmpeg 转成 44.1k 单声道 wav，
    # 并截取前 30 秒（符合平台"参考音频 8~30 秒"的建议）；ASR 也用同一段，
    # 保证转写文本与上传音频逐字对齐（克隆质量的关键）。
    import subprocess as _sp
    from backend.services.media import ffmpeg_exe, ffmpeg_available
    clone_src = src
    if ffmpeg_available():
        wav = src.with_suffix(".reg.wav")
        try:
            _sp.run([ffmpeg_exe(), "-y", "-i", str(src), "-t", "30",
                     "-ar", "44100", "-ac", "1", str(wav)],
                    check=True, capture_output=True, timeout=120)
            if wav.exists() and wav.stat().st_size > 1024:
                clone_src = wav
        except Exception:
            clone_src = src
    if clone_src is src and not str(src).lower().endswith((".wav", ".mp3", ".pcm", ".opus")):
        raise HTTPException(400, "录音格式不支持（仅 wav/mp3/pcm/opus），"
                                 "请用 Chrome/Edge 重试或上传 wav/mp3 文件")

    from backend.services.voice_client import SiliconFlowTTS
    # 平台的 customName 只认 ASCII，内部用随机 ID，显示名存在本地记录里
    internal_name = "pp_" + uuid.uuid4().hex[:10]
    # 克隆质量的关键：转写必须与音频内容一致。没传就现场 ASR 一份。
    if not transcript.strip():
        try:
            from backend.services.asr_client import create_asr
            _asr = create_asr(config.asr_url, config.asr_api_key,
                              getattr(config, "asr_model", ""))
            transcript = (_asr.transcribe(str(clone_src)) or "")[:300]
        except Exception:
            transcript = ""
    if not transcript.strip():
        raise HTTPException(400, "没听清这段录音，请靠近麦克风用普通话重录一段（10 秒以上）")
    uri = SiliconFlowTTS.upload_voice(config.tts_api_key, str(clone_src),
                                       internal_name, transcript)
    if not uri:
        raise HTTPException(502, "音色注册失败，请更换一段更清晰的录音")
    from datetime import datetime
    record = {"name": name[:12] or "家长", "uri": uri, "sample": str(clone_src),
              "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
    store.add_voice(record)
    return record


@app.get("/api/voice/list")
def voice_list():
    return {"voices": store.voices()}


@app.post("/api/voice/delete")
def voice_delete(body: dict):
    """删除一个已注册音色（-uri 精确匹配）。"""
    uri = (body.get("uri") or "").strip()
    if not uri:
        raise HTTPException(400, "缺少 uri")
    return {"ok": store.remove_voice(uri)}


@app.post("/api/tts")
def tts(body: dict):
    """单句合成（供前端试听/热链路用）：优先云端端点，失败退 edge-tts。
    body.voice 传注册音色的 uri 时，用该音色合成（亲子声线）。"""
    from backend.services.voice_client import create_tts_generator, voice_for_role
    from backend.agents.generation.voice import _edge_tts, _edge_voice, _is_english
    from backend.services.text_clean import speakable, is_speakable
    text = speakable(body.get("text", ""))
    if not is_speakable(text):
        raise HTTPException(400, "文本不可朗读")
    out = config.OUTPUT_DIR / "tts_cache" / f"{uuid.uuid4().hex[:10]}.wav"
    out.parent.mkdir(parents=True, exist_ok=True)
    custom_voice = (body.get("voice") or "").strip()
    # 云端 CosyVoice 是中文音色，读英文单词会逐字母念/串味。英文问答的答案
    # 直接走 edge-tts 英文音色；家长克隆音色是用户主动选的，仍按用户选择走云端。
    en_text = _is_english(text)
    ok = False
    if _endpoint_ready(config.tts_api_url) and not (en_text and not custom_voice):
        gen = create_tts_generator(config.tts_api_url, config.tts_api_key,
                                   config.tts_model)
        if gen is not None:
            try:
                voice = custom_voice or voice_for_role(body.get("role", "narrator"))
                ok = bool(gen.with_voice(voice)
                          .infer_text(text, output_file=str(out),
                                      emotion=body.get("emotion", "")))
            except Exception:
                ok = False
    if not ok:
        ok = _edge_tts(text, out, _edge_voice(body.get("role", "narrator"), text))
    if not ok:
        raise HTTPException(502, "tts failed")
    return FileResponse(str(out), media_type="audio/wav")
