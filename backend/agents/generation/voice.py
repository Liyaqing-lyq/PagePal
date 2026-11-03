"""配音 Agent（创新点⑥分角色情感配音 + ⑩声线克隆 + SFX 混音）：
分镜里的台词按 role 打不同音色与情绪；<SFX> 标签抽出后走音效生成，
按时间点混进音轨；旁白用基础音色或家长克隆音色（voice_register 注册）。
"""

import re
from pathlib import Path
from typing import Dict, Optional

from backend import config
from backend.services.tts_client import TTSGenerator
from backend.services.sfx_client import AudioGenerator, synthesize_ambient
from backend.services.text_clean import speakable, is_speakable
from backend.services.voice_client import create_tts_generator, voice_for_role

# 角色 -> 基础音色映射（与前端音色表一致；克隆音色以 book 级配置覆盖）
DEFAULT_VOICE_MAP = {"narrator": "tianmeixiaoyuan"}

EMOTION_PROMPT = {
    "happy": "开心明快的语气",
    "sad": "低落难过的语气",
    "gentle": "温柔安抚的语气",
    "excited": "兴奋期待的语气",
}

# 情绪 → 语速：叠在全局语速之上（情绪只能通过参数表达，不能写进朗读文本）
EMOTION_SPEED = {"excited": 1.08, "happy": 1.05, "sad": 0.92, "gentle": 0.96}


def _speed_for(emotion_key: str = "") -> float:
    base = getattr(config, "tts_speed", 1.15) or 1.0
    return round(base * EMOTION_SPEED.get(emotion_key, 1.0), 3)


def _emotion_text(text: str, emotion_key: str) -> str:
    """情绪的可朗读表达：只补句末韵律标点，绝不注入"用X语气说"这类元指令。

    元指令一旦进 input 就会被 TTS 原样念出来（真实踩过的坑），
    所以情绪一律走"音色 + 语速 + 句末标点"这条参数通道。"""
    s = (text or "").strip()
    if not s:
        return s
    if s[-1] in "。！？!?":
        return s
    return s + ("！" if emotion_key in ("happy", "excited") else "。")

_SFX_RE = re.compile(r"(<SFX>)(.*?)(</SFX>)", re.DOTALL)
_tts_client = None
_sfx_gen = None


def _get_tts():
    """TTS 客户端：未配置时返回 None，调用方退到 edge-tts。"""
    global _tts_client
    if _tts_client is None:
        _tts_client = create_tts_generator(config.tts_api_url,
                                           getattr(config, "tts_api_key", ""),
                                           getattr(config, "tts_model", ""))
    return _tts_client


def _get_sfx():
    """音效生成器；端点没配就返回 None，直接走本地合成，不打无效请求日志。"""
    global _sfx_gen
    url = config.text2audio_url or ""
    if not url.startswith(("http://", "https://")) or "xxxx" in url:
        return None
    if _sfx_gen is None:
        _sfx_gen = AudioGenerator(config.text2audio_url,
                                  config.text2audio_api_key,
                                  config.text2audio_model)
    return _sfx_gen


def _split_sfx(text: str):
    """沿用故事写作里的 <SFX> 约定：普通文本与音效标签分段。
    返回 [(text, is_sfx)]"""
    parts, last = [], 0
    for m in _SFX_RE.finditer(text):
        if m.start() > last and text[last:m.start()].strip():
            parts.append((text[last:m.start()].strip(), False))
        if m.group(2).strip():
            parts.append((m.group(2).strip(), True))
        last = m.end()
    if last < len(text) and text[last:].strip():
        parts.append((text[last:].strip(), False))
    return parts or [(text.strip() or "…", False)]


EDGE_VOICE_MAP = {
    "narrator": "zh-CN-XiaoxiaoNeural",
    "child": "zh-CN-XiaoyiNeural",
    "default": "zh-CN-XiaoxiaoNeural",
}


def _edge_tts(text: str, out: Path, voice: str = "zh-CN-XiaoxiaoNeural") -> bool:
    """edge-tts 兜底：云端 TTS 未配置/调用失败时，用微软公共语音合成，
    保证演示现场永远有真实人声，而不是静音。edge-tts 输出 mp3，用 ffmpeg 转 wav。"""
    try:
        import asyncio
        import subprocess
        import edge_tts
        from backend.services.media import ffmpeg_available, ffmpeg_exe
        if not ffmpeg_available():
            return False
        tmp = out.with_suffix(".mp3")
        asyncio.run(edge_tts.Communicate(text, voice).save(str(tmp)))
        if not tmp.exists() or tmp.stat().st_size == 0:
            return False
        subprocess.run([ffmpeg_exe(), "-y", "-i", str(tmp),
                        "-ar", "16000", "-ac", "1", str(out)],
                       check=True, capture_output=True, timeout=60)
        tmp.unlink(missing_ok=True)
        return out.exists() and out.stat().st_size > 0
    except Exception:
        return False


def _tts_ready() -> bool:
    """云端 TTS 是否已配置（空值/占位符都视为未配置，直接走 edge-tts 兜底）。"""
    url = config.tts_api_url or ""
    return url.startswith(("http://", "https://")) and "xxxx" not in url


def render(shot: Dict, out_dir: Path, narrator_voice: Optional[str] = None) -> Path:
    """生成一页的完整音轨 wav，返回路径。片段文件按顺序落到 audio/ 目录。"""
    audio_dir = out_dir / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    # 清掉上一页遗留的片段（seg_*/line_* 不分页，会被下一页覆盖），
    # 否则目录里会留下带旧内容的孤儿 wav，排查问题时极易误导。
    for stale in list(audio_dir.glob("seg_*.wav")) + list(audio_dir.glob("line_*.wav")):
        try:
            stale.unlink()
        except Exception:
            pass
    voice_map = dict(DEFAULT_VOICE_MAP)
    if narrator_voice:
        voice_map["narrator"] = narrator_voice

    clips = []
    for idx, (text, is_sfx) in enumerate(_split_sfx(shot.get("narration", ""))):
        clips.append(_render_narration(text, is_sfx, idx, audio_dir,
                                       narrator_voice=narrator_voice))

    for line in shot.get("lines", []):
        role = line.get("role", "narrator")
        spoken_text = speakable(line.get("text", ""))
        if not is_speakable(spoken_text):
            continue  # 读不出来的台词宁可跳过，也不让合成念出杂音
        out = audio_dir / f"line_{len(clips):02d}.wav"
        spoken = False
        if _tts_ready():
            emotion_key = line.get("emotion", "")
            spoken = _cloud_tts(_emotion_text(spoken_text, emotion_key), out, role,
                                emotion=emotion_key,
                                speed=_speed_for(emotion_key),
                                narrator_voice=narrator_voice)
        if not spoken:
            spoken = _edge_tts(spoken_text, out,
                              EDGE_VOICE_MAP.get(role, EDGE_VOICE_MAP["default"]))
        if spoken:
            clips.append(out)

    merged = _concat_wavs(clips, audio_dir / f"p{shot.get('page_no', 0):03d}.wav")
    return merged


def _cloud_tts(text: str, out: Path, role: str = "narrator", emotion: str = "",
               speed: float | None = None, narrator_voice: Optional[str] = None) -> bool:
    """云端 TTS：按角色选音色，按情绪调语速；家长克隆音色优先覆盖旁白。

    emotion 传的是 happy/sad/gentle/excited 这类 key；只有在
    TTS_EMOTION_INSTRUCT=1 且模型支持自然语言指令时才会转成中文短语，
    默认不拼进待朗读文本（否则会被念出来）。
    """
    gen = _get_tts()
    if gen is None:
        return False
    try:
        # speech: 开头的 uri 是注册过的家长音色（亲子声线克隆）
        if narrator_voice and (role in ("narrator", "旁白") or ":" in str(narrator_voice)):
            voice = narrator_voice
        else:
            voice = voice_for_role(role)
        if hasattr(gen, "with_voice"):
            gen = gen.with_voice(voice)
        return bool(gen.infer_text(text, output_file=str(out),
                                   emotion=EMOTION_PROMPT.get(emotion, ""),
                                   speed=speed))
    except Exception as e:
        print(f"[voice] 云端 TTS 失败: {e}")
        return False


def _render_narration(text: str, is_sfx: bool, idx: int, audio_dir: Path,
                      narrator_voice: Optional[str] = None) -> Path:
    out = audio_dir / f"seg_{idx:02d}.wav"
    if is_sfx:
        try:
            path = _get_sfx().generate(prompt=f"音效：{text}", duration=2,
                                       output_file=str(out))
            if path:
                return Path(path)
        except Exception:
            pass
        # 音效服务不可用时本地合成一段氛围音，而不是留静音
        if synthesize_ambient(text, 2, str(out)):
            return out
        return _silence(out)
    clean = speakable(text)
    if not is_speakable(clean):
        return _silence(out)  # 读不出来的旁白用短静音占位，时间轴不乱
    if _tts_ready():
        if _cloud_tts(clean, out, role="narrator", speed=_speed_for(),
                      narrator_voice=narrator_voice):
            return out
    if _edge_tts(clean, out):
        return out
    return _silence(out)


def _silence(out: Path, seconds: float = 0.6) -> Path:
    """TTS/音效失败时用短静音占位，保证时间轴不乱。"""
    import wave
    out.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(out), "w") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x00" * int(16000 * seconds) * 2)
    return out


def _concat_wavs(clips, target: Path) -> Path:
    import wave
    data = []
    params = None
    for c in clips:
        if not c or not Path(c).exists():
            continue
        with wave.open(str(c), "rb") as w:
            if params is None:
                params = (w.getnchannels(), w.getsampwidth(), w.getframerate())
            data.append(w.readframes(w.getnframes()))
    if params is None:
        return _silence(target, 1.0)
    with wave.open(str(target), "wb") as w:
        w.setnchannels(params[0])
        w.setsampwidth(params[1])
        w.setframerate(params[2])
        for d in data:
            w.writeframes(d)
    return target
