"""服务入口：uvicorn backend.app:app --host 0.0.0.0 --port 5000
对外暴露的接口与旧版（story_tts_server）保持路径兼容，前端无感迁移。"""

import asyncio
import json
import shutil
import time
import uuid
from pathlib import Path
from typing import Optional
from urllib.parse import quote

from fastapi import FastAPI, UploadFile, File, HTTPException, Request
from fastapi.responses import StreamingResponse, FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from backend import config
from backend.orchestrator.trace import TraceBus, get_bus
from backend.storage.store import Store
from backend.schemas import QARecord

app = FastAPI(title="PagePal", version="0.1.0")
store = Store(config.DATA_DIR)

_FRONTEND = Path(__file__).parent.parent / "frontend" / "static"
app.mount("/static", StaticFiles(directory=str(_FRONTEND)), name="static")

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
    """上传绘本页图（按文件名排序即页序），触发冷链路。"""
    book_id = f"book_{uuid.uuid4().hex[:8]}"
    page_dir = config.OUTPUT_DIR / book_id / "pages"
    page_dir.mkdir(parents=True, exist_ok=True)
    saved = []
    for f in sorted(files, key=lambda x: x.filename or ""):
        dst = page_dir / Path(f.filename or "page.jpg").name
        with open(dst, "wb") as out:
            shutil.copyfileobj(f.file, out)
        saved.append(dst)

    from backend.orchestrator.pipeline import ColdPipeline
    bus = TraceBus()
    _jobs[book_id] = {"status": "running", "trace_id": bus.run_id, "pages": len(saved)}
    asyncio.get_event_loop().run_in_executor(None, _run_pipeline, book_id, saved, bus)
    return {"book_id": book_id, "pages": len(saved), "trace_id": bus.run_id}


def _run_pipeline(book_id, pages, bus: TraceBus):
    from backend.orchestrator.pipeline import ColdPipeline
    try:
        result = ColdPipeline(bus).run(book_id, pages)
        _jobs[book_id].update(status="ready", result=result)
    except Exception as e:
        _jobs[book_id].update(status="failed", error=str(e)[:300])
        bus.emit("pipeline", "fail", book_id=book_id, error=str(e)[:300])


@app.get("/api/book/{book_id}/pipeline-status")
def pipeline_status(book_id: str):
    job = _jobs.get(book_id)
    if not job:
        raise HTTPException(404, "unknown book")
    return job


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

    pages = []
    for p in data["pages"]:
        no = int(p["page_no"])
        seg = segs.get(no)
        rec = {
            "page_no": no,
            "text": clean_text(seg.caption) if seg else clean_text(p.get("ocr_text", "")),
            "scene": clean_scene(p.get("vlm_description", "")),
            "characters": p.get("characters", []),
            "ocr_text": p.get("ocr_text", ""),
            "image_path": p.get("image_path", ""),
            "clip": None, "audio": None, "image": None,
            "t_start": seg.t_start if seg else 0.0,
            "t_end": seg.t_end if seg else 0.0,
        }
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
        yield f"data: {json.dumps({'stage': 'nlu', 'intent': nlu['intent']}, ensure_ascii=False)}\n\n"

        text, evidences = qa.answer(book_id, nlu["query"])
        text = guard.wrap_output(text)
        # 逐句流式下发，前端边收边请求 TTS（首字出声 < 2s 的关键）
        for sentence in _sentences(text):
            yield f"data: {json.dumps({'stage': 'answer', 'text': sentence}, ensure_ascii=False)}\n\n"
        if evidences:
            yield f"data: {json.dumps({'stage': 'evidence', 'segments': [
                {'segment_id': s.segment_id, 'page_no': s.page_no,
                 't_start': s.t_start, 't_end': s.t_end} for s in evidences]},
                ensure_ascii=False)}\n\n"
        store.append_history(session_id, QARecord(
            session_id=session_id, role="assistant", text=text,
            evidences=[s.segment_id for s in evidences]))
        yield f"data: {json.dumps({'stage': 'done', 'cost_ms': int((time.time() - t0) * 1000)}, ensure_ascii=False)}\n\n"

    store.append_history(body.get("session_id", "default"),
                         QARecord(session_id=body.get("session_id", "default"),
                                  role="user", text=question))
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
    return [r.model_dump() for r in store.load_history(session_id)]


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
async def asr(request: Request):
    """语音识别：接收浏览器录的一小段音频，返回文字。

    优先级：云端 ASR（SenseVoice）→ 失败返回空串，前端仍可用浏览器识别兜底。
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
    try:
        raw.unlink()
    except Exception:
        pass
    return {"text": text or "", "source": "cloud"}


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
    return store.bookshelf()


@app.post("/api/voice/register")
async def voice_register(file: UploadFile = File(...), name: str = "家长",
                         transcript: str = ""):
    """家长录一段声音注册伴读音色（创新点⑩）：上传参考音频换回音色 uri，
    uri 存进 data/voices.json，后续冷链路的旁白自动用这个音色。"""
    if not _endpoint_ready(config.voice_clone_tts_api_url):
        raise HTTPException(503, "音色注册服务未配置")
    voice_dir = config.DATA_DIR / "voices"
    voice_dir.mkdir(parents=True, exist_ok=True)
    src = voice_dir / f"{uuid.uuid4().hex[:10]}_{Path(file.filename or 'voice.wav').name}"
    with open(src, "wb") as f:
        shutil.copyfileobj(file.file, f)

    from backend.services.voice_client import SiliconFlowTTS
    uri = SiliconFlowTTS.upload_voice(config.tts_api_key, str(src),
                                      name[:20] or "家长", transcript)
    if not uri:
        raise HTTPException(502, "音色注册失败，请更换一段更清晰的录音")
    from datetime import datetime
    record = {"name": name, "uri": uri, "sample": str(src),
              "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
    store.add_voice(record)
    return record


@app.get("/api/voice/list")
def voice_list():
    return {"voices": store.voices()}


@app.post("/api/tts")
def tts(body: dict):
    """单句合成（供前端试听/热链路用）：优先云端端点，失败退 edge-tts。"""
    from backend.services.voice_client import create_tts_generator, voice_for_role
    from backend.agents.generation.voice import _edge_tts
    from backend.services.text_clean import speakable, is_speakable
    text = speakable(body.get("text", ""))
    if not is_speakable(text):
        raise HTTPException(400, "文本不可朗读")
    out = config.OUTPUT_DIR / "tts_cache" / f"{uuid.uuid4().hex[:10]}.wav"
    out.parent.mkdir(parents=True, exist_ok=True)
    ok = False
    if _endpoint_ready(config.tts_api_url):
        gen = create_tts_generator(config.tts_api_url, config.tts_api_key,
                                   config.tts_model)
        if gen is not None:
            try:
                ok = bool(gen.with_voice(voice_for_role(body.get("role", "narrator")))
                          .infer_text(text, output_file=str(out),
                                      emotion=body.get("emotion", "")))
            except Exception:
                ok = False
    if not ok:
        ok = _edge_tts(text, out)
    if not ok:
        raise HTTPException(502, "tts failed")
    return FileResponse(str(out), media_type="audio/wav")
