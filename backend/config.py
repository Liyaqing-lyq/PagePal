"""全局配置：所有服务端点、密钥、参数均通过环境变量注入，未设置时为占位符。
部署时复制 deploy/env.example 为 .env 并填入真实值。"""

import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
TARGET_DIR = Path(os.environ.get("TARGET_DIR", PROJECT_ROOT))

# 加载项目根目录 .env（存在则注入环境变量；优先级：系统环境变量 > .env）
_env_file = PROJECT_ROOT / ".env"
if _env_file.exists():
    with open(_env_file, encoding="utf-8") as _f:
        for _line in _f:
            _line = _line.strip()
            if not _line or _line.startswith("#") or "=" not in _line:
                continue
            _k, _, _v = _line.partition("=")
            _k, _v = _k.strip(), _v.strip().strip("'\"")
            os.environ.setdefault(_k, _v)

DATA_DIR = TARGET_DIR / "data"
OUTPUT_DIR = TARGET_DIR / "output"
TRACE_DIR = OUTPUT_DIR / "traces"


def _env(key, default="xxxx"):
    return os.environ.get(key, default)


# ---------------- 生成类服务（OpenAI 兼容接口为主） ----------------

# 故事写作 / 分镜 / 问答等文本生成
llm_url = _env("LLM_URL", _env("SIMPLE_STORY_WRITER_URL"))
llm_api_key = _env("LLM_API_KEY", _env("SIMPLE_STORY_WRITER_API_KEY"))
llm_model = _env("LLM_MODEL", "deepseek-v3.2")

# 小模型（简单问题路由，压首 token 延迟）
llm_lite_model = _env("LLM_LITE_MODEL", "qwen3-30b-a3b")

# 图像理解（VL）
image_analysis_url = _env("IMAGE_ANALYSIS_URL")
image_api_key = _env("IMAGE_API_KEY")
image_model = _env("IMAGE_MODEL", "qwen3-vl-30b-a3b-instruct")

# OCR：优先本地 PaddleOCR，不可用时走 VL 模型兜底
ocr_backend = _env("OCR_BACKEND", "auto")  # auto | paddle | vlm

# 图像生成
text2image_url = _env("TEXT2IMAGE_URL")
text2image_api_key = _env("TEXT2IMAGE_API_KEY")
text2image_model = _env("TEXT2IMAGE_MODEL", "gemini-3-pro-image")
# 参考图编辑模型：ref/img2img 路线必须用支持 image 入参的模型（Qwen-Image-Edit 系列）。
# 用 Kolors 时 image 字段会被忽略，参考图等于没传，出图完全靠提示词想象。
text2image_edit_model = _env("TEXT2IMAGE_EDIT_MODEL", "Qwen/Qwen-Image-Edit-2509")

# 导入时自动擦除页图水印（Qwen-Image-Edit，约 0.3 元/页；关掉则成片保留原水印）
dewatermark_enabled = _env("DEWATERMARK", "1").strip().lower() not in (
    "0", "false", "off", "no")

# PDF 导入是否跳过第 1 页封面（封面只有书名和出版社，做成视频没有信息量）
skip_pdf_cover = _env("SKIP_PDF_COVER", "1").strip().lower() not in (
    "0", "false", "off", "no")

# 图生视频
image2video_url = _env("IMAGE2VIDEO_URL")
image2video_api_key = _env("IMAGE2VIDEO_API_KEY")
image2video_model = _env("IMAGE2VIDEO_MODEL", "doubao-seedance-1.0-lite-i2v")

# TTS / 语音克隆（硅基流动走 /v1/audio/speech；未配置自动退 edge-tts）
tts_api_url = _env("TTS_API_URL")
tts_api_key = _env("TTS_API_KEY", _env("LLM_API_KEY"))
tts_model = _env("TTS_MODEL", "FunAudioLLM/CosyVoice2-0.5B")
# 绘本朗读整体语速：1.15 实测偏赶，句尾音节会被压短（"话没说完"），
# 现在放慢到 1.05，长旁白靠"旁白字数上限"收敛，不靠加快语速。
tts_speed = float(_env("TTS_SPEED", "1.05"))
voice_clone_tts_api_url = _env("VOICE_CLONE_TTS_API_URL", _env("TTS_API_URL"))
enroll_server_url = _env("ENROLL_SERVER_URL")

# 音效 / 背景音乐
text2audio_url = _env("TEXT2AUDIO_URL")
text2audio_api_key = _env("TEXT2AUDIO_API_KEY")
text2audio_model = _env("TEXT2AUDIO_MODEL", "audio1.0")
text2music_url = _env("TEXT2MUSIC_URL")
text2music_api_key = _env("TEXT2MUSIC_API_KEY")
text2music_model = _env("TEXT2MUSIC_MODEL", "imagination-bgm")

# ASR（WebSocket 流式，赛题网关）
asr_ws_server_url = _env("ASR_WS_SERVER_URL")
# ASR（HTTP 文件识别，硅基流动 SenseVoice）；两者都没配则前端用浏览器识别
asr_url = _env("ASR_URL")
asr_api_key = _env("ASR_API_KEY", _env("LLM_API_KEY"))
asr_model = _env("ASR_MODEL", "FunAudioLLM/SenseVoiceSmall")

# Embedding（视频索引向量化；未配置时检索自动退化为纯 BM25）
embedding_url = _env("EMBEDDING_URL")
embedding_api_key = _env("EMBEDDING_API_KEY")
embedding_model = _env("EMBEDDING_MODEL", "BAAI/bge-m3")
# 语义相似度绝对门槛：低于此值判定"书里没提到"，防幻觉第一道闸
embedding_sim_floor = float(_env("EMBEDDING_SIM_FLOOR", "0.42"))

# 视觉检测服务（SAM 分割 + 开放词汇检测，本地推理服务）
detection_url = _env("DETECTION_URL")

# NLU 兼容旧接口（保留参考代码的变量名，避免改动面扩大）
nlu_url = _env("NLU_URL")
nlu_api_key = _env("NLU_API_KEY")
nlu_model = _env("NLU_MODEL", llm_lite_model)


# ---------------- 链路参数 ----------------

# 检索
retrieval_top_k = int(_env("RETRIEVAL_TOP_K", "3"))      # 进入证据的段数
retrieval_rrf_k = int(_env("RETRIEVAL_RRF_K", "60"))     # RRF 融合常数
retrieval_conf_floor = float(_env("RETRIEVAL_CONF_FLOOR", "0.35"))  # 低于此置信度走"书里没有"降级

# 延迟预算（秒），用于埋点统计与面板展示
latency_budget = {
    "asr_first_token": 0.3,
    "retrieve": 0.3,
    "llm_first_token": 0.7,
    "tts_first_segment": 0.5,
    "e2e_first_voice": 2.0,
}

# 生成链
image_max_retry = int(_env("IMAGE_MAX_RETRY", "2"))      # 一致性自检不过时的重试上限
video_fallback = _env("VIDEO_FALLBACK", "kenburns")      # 视频超时降级：kenburns | static
video_parallel = int(_env("VIDEO_PARALLEL", "4"))        # 图生视频并发等待数（整本一次提交）
# 成片动画模式：auto(中文→分镜动画 / 英文→i2v) | layered | i2v
# 分镜动画（layered 通道）：director 按 narrative_event 把每页排成 2-4 个镜头，
#   整页镜头带字缓推（读字），特写镜头只取画面区（不含文字），镜头间叠化。
#   每个镜头只做一次整体仿射，结构上不可能出现文字重影；纯本地零 API 成本。
animation_mode = _env("ANIMATION_MODE", "auto").strip().lower()

# 缓存
qa_cache_size = int(_env("QA_CACHE_SIZE", "256"))

# 内容安全
safety_wordlist_path = DATA_DIR / "safety_wordlist.txt"
age_default = _env("AGE_DEFAULT", "3-6")

# 对话历史
history_dir = DATA_DIR / "history"


for _d in (DATA_DIR, OUTPUT_DIR, TRACE_DIR, history_dir):
    _d.mkdir(parents=True, exist_ok=True)
