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

# 片段之间的"呼吸"：无缝拼接会让每句尾音被下一句吞掉，听感像"话没说完"。
SEG_GAP = 0.30      # 旁白小段之间
LINE_GAP = 0.45     # 台词之后（角色说话要留停顿，孩子才跟得上）
SFX_SECONDS = 1.2   # 音效别太长，插在句子中间会打断朗读节奏


def _speed_for(emotion_key: str = "") -> float:
    base = getattr(config, "tts_speed", 1.15) or 1.0
    return round(base * EMOTION_SPEED.get(emotion_key, 1.0), 3)


def _tail_fade(path: Path, ms: int = 120) -> Path:
    """给片段尾部加一段线性淡出。

    CosyVoice 的结尾常常是"还在响就 abrupt 收"，接上静音后听感就是
    最后一个字被切掉（用户说的"说不完话"）。120ms 淡出足够自然收尾，
    再长就要吃掉最后一个字的韵母了。
    """
    import array
    import wave
    try:
        with wave.open(str(path), "rb") as w:
            ch, width, rate = (w.getnchannels(), w.getsampwidth(),
                               w.getframerate())
            raw = w.readframes(w.getnframes())
        if width != 2 or not raw:
            return path
        a = array.array("h")
        a.frombytes(raw)
        n = min(int(rate * ms / 1000) * ch, len(a))
        for i in range(n):                      # 最后 n 个样本线性衰减到 0
            j = len(a) - n + i
            a[j] = int(a[j] * (n - i) / n)
        with wave.open(str(path), "wb") as w:
            w.setnchannels(ch)
            w.setsampwidth(width)
            w.setframerate(rate)
            w.writeframes(a.tobytes())
    except Exception:
        pass
    return path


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

# 英文绘本必须用英文音色：edge-tts 拿中文音色读英文单词，发音是逐个字母念的
EDGE_VOICE_MAP_EN = {
    "narrator": "en-US-JennyNeural",
    "child": "en-US-AnaNeural",
    "default": "en-US-JennyNeural",
}


def _is_english(text: str) -> bool:
    """这段文本是否以英文为主：没有汉字、且有足够拉丁字母。
    混排（中文书里夹英文单词）以汉字为准，仍走中文音色。"""
    s = (text or "").strip()
    if not s:
        return False
    han = sum(1 for ch in s if "\u4e00" <= ch <= "\u9fff")
    alpha = sum(1 for ch in s if ch.isascii() and ch.isalpha())
    return han == 0 and alpha >= 3


def _edge_voice(role: str, text: str) -> str:
    """按文本语言与角色挑 edge-tts 音色。"""
    table = EDGE_VOICE_MAP_EN if _is_english(text) else EDGE_VOICE_MAP
    return table.get(role, table["default"])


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
        # 固定临时名、只覆盖不删除：整本 27 页逐页 unlink 会累计到 50 次，
        # 触发平台的 safe-delete 批量删除保护，把生成进程直接杀在半路。
        tmp = out.with_suffix(".mp3")
        asyncio.run(edge_tts.Communicate(text, voice).save(str(tmp)))
        if not tmp.exists() or tmp.stat().st_size == 0:
            return False
        subprocess.run([ffmpeg_exe(), "-y", "-i", str(tmp),
                        "-ar", "16000", "-ac", "1", str(out)],
                       check=True, capture_output=True, timeout=60)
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
    # 不再逐页 unlink 旧片段：seg_*/line_* 本来就按 idx 覆盖写，残留的孤儿
    # 文件不会被本次 _plan_track 引用。整本 27 页累计删到 50 个会触发平台的
    # safe-delete 批量删除保护，直接把生成进程杀在第 7 页（已踩过两次）。
    voice_map = dict(DEFAULT_VOICE_MAP)
    if narrator_voice:
        voice_map["narrator"] = narrator_voice

    # 台词与旁白分工：复述旁白的台词顶替原句、留在原位，别把一句念两遍
    # （用户反馈的"第一页说的东西不对"就是旁白+台词把同一句说了两次，顺序还反了）。
    seq = _plan_track(shot.get("narration", ""), shot.get("lines", []))
    clips = []          # [(wav, 后面要留的静音秒数)]
    for idx, (kind, payload) in enumerate(seq):
        if kind == "line":
            clip = _render_line(payload, idx, audio_dir, narrator_voice=narrator_voice)
            gap = LINE_GAP
        else:
            is_sfx = kind == "sfx"
            clip = _render_narration(payload, is_sfx, idx, audio_dir,
                                     narrator_voice=narrator_voice)
            gap = 0.05 if is_sfx else SEG_GAP
        if clip:
            clips.append((clip, gap))

    merged = _concat_wavs(clips, audio_dir / f"p{shot.get('page_no', 0):03d}.wav")
    return merged


def _render_line(line: Dict, idx: int, audio_dir: Path,
                 narrator_voice: Optional[str] = None):
    """一句角色台词 -> wav。合成失败返回 None（不占位，免得插一段静音）。"""
    role = line.get("role", "narrator")
    spoken_text = line.get("text", "")
    out = audio_dir / f"line_{idx:02d}.wav"
    if _is_english(spoken_text):
        # 云端是中文 CosyVoice，英文台词交给它读会逐个字母念/串味；
        # 英文绘本的角色台词直接走 edge-tts 英文音色。
        if _edge_tts(spoken_text, out, _edge_voice(role, spoken_text)):
            return _tail_fade(out)
        return None
    if _tts_ready():
        emotion_key = line.get("emotion", "")
        if _cloud_tts(_emotion_text(spoken_text, emotion_key), out, role,
                      emotion=emotion_key,
                      speed=_speed_for(emotion_key),
                      narrator_voice=narrator_voice):
            return _tail_fade(out)
    if _edge_tts(spoken_text, out, _edge_voice(role, spoken_text)):
        return _tail_fade(out)
    return None


_CLAUSE = re.compile(r"[^。！？；!?，,、]+[。！？；!?，,、]?")
_END = re.compile(r"[。！？；!?]\s*$")


def _clauses(text: str) -> list:
    """按标点切分句；"夜里，"这种没说完的短头粘到下一句，避免摘除后留下半截话。"""
    merged = []
    for c in (x for x in _CLAUSE.findall(text or "") if x.strip()):
        if merged and not _END.search(merged[-1]) and _zh_len(merged[-1]) < 5:
            merged[-1] += c
        else:
            merged.append(c)
    return merged


def _strip_sfx(text: str) -> str:
    """去掉 <SFX> 标签，只留可比对的字面内容。"""
    return _SFX_RE.sub("", str(text or ""))


def _zh_len(s: str) -> int:
    return len(re.findall(r"[\u4e00-\u9fff]", s or ""))


def _gram_overlap(base: str, line: str) -> float:
    """line 的中文 2-gram 有多少出现在 base 里（短句比 difflib 更稳）。"""
    grams = [line[i:i + 2] for i in range(len(line) - 1)]
    grams = [g for g in grams if re.fullmatch(r"[\u4e00-\u9fff]{2}", g)]
    if not grams:
        return 0.0
    return sum(1 for g in grams if g in base) / len(grams)


def _rebuild(parts, dropped) -> str:
    """按 dropped={(段号,句号)} 从旁白里摘掉分句，<SFX> 原样保留。"""
    out = []
    for pi, (t, is_sfx) in enumerate(parts):
        if is_sfx:
            out.append(f"<SFX>{t}</SFX>")
            continue
        cs = _clauses(t)
        out.append("".join(c for ci, c in enumerate(cs) if (pi, ci) not in dropped))
    return "".join(out)


def _plan_track(narration: str, lines) -> list:
    """排出这一页的音轨顺序：[(kind, payload)]，kind ∈ {narr, sfx, line}。

    台词如果复述了旁白的某一句，就用台词**顶替那一句**（角色亲口说，比旁白
    再念一遍自然），并保持它在旁白中的原始位置——否则"先念旁白再念台词"
    会把剧情顺序讲反，听起来就是"说的东西不对"。
    """
    parts = _split_sfx(narration or "")
    slots = [(pi, ci, c) for pi, (t, is_sfx) in enumerate(parts) if not is_sfx
             for ci, c in enumerate(_clauses(t))]
    taken, rest = {}, []
    for line in lines or []:
        text = speakable(line.get("text", ""))
        if not is_speakable(text):
            continue
        best, bidx = 0.0, None
        for s in slots:
            if s[:2] in taken:
                continue
            r = _gram_overlap(s[2], text)
            if r > best:
                best, bidx = r, s[:2]
        item = {**line, "text": text}
        if bidx and best >= 0.5:
            taken[bidx] = item
            print(f"[voice] 台词顶替旁白：{text}")
        else:
            rest.append(item)

    seq = []
    for pi, (t, is_sfx) in enumerate(parts):
        if is_sfx:
            seq.append(("sfx", t))
            continue
        for ci, c in enumerate(_clauses(t)):
            hit = taken.get((pi, ci))
            seq.append(("line", hit) if hit else ("narr", c))
    seq += [("line", l) for l in rest]
    return _compact(seq)


def _compact(seq) -> list:
    """把相邻的旁白分句并成一段，减少 TTS 请求数（也更像一口气读完）。"""
    out = []
    for kind, payload in seq:
        if kind == "narr" and out and out[-1][0] == "narr":
            out[-1] = ("narr", out[-1][1] + payload)
        else:
            out.append((kind, payload))
    return out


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
        # speech: 开头的 uri 是注册过的家长音色（亲子声线克隆）。
        # 只替换旁白；角色台词保持各自的音色——否则整页（包括角色对话）
        # 全是家长一个人的声音，既失真也丢掉了分角色配音（创新点⑥）。
        if narrator_voice and role in ("narrator", "旁白"):
            voice = narrator_voice
        else:
            voice = voice_for_role(role)
        if hasattr(gen, "with_voice"):
            gen = gen.with_voice(voice)
        return bool(gen.infer_text(text, output_file=str(out),
                                   lang="en" if _is_english(text) else "cn",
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
            path = _get_sfx().generate(prompt=f"音效：{text}", duration=SFX_SECONDS,
                                       output_file=str(out))
            if path:
                return Path(path)
        except Exception:
            pass
        # 音效服务不可用时本地合成一段氛围音，而不是留静音
        if synthesize_ambient(text, SFX_SECONDS, str(out)):
            return out
        return _silence(out)
    clean = speakable(text)
    if not is_speakable(clean):
        return _silence(out)  # 读不出来的旁白用短静音占位，时间轴不乱
    if _is_english(clean):
        # 英文绘本旁白：中文云端音色念英文会串味甚至合成失败，
        # 统一用 edge-tts 英文音色，保证 27 页每页都有真实人声。
        if _edge_tts(clean, out, _edge_voice("narrator", clean)):
            return _tail_fade(out)
        return _silence(out)
    if _tts_ready():
        if _cloud_tts(clean, out, role="narrator", speed=_speed_for(),
                      narrator_voice=narrator_voice):
            return _tail_fade(out)
    if _edge_tts(clean, out, _edge_voice("narrator", clean)):
        return _tail_fade(out)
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


def _silence_bytes(seconds: float, params) -> bytes:
    ch, width, rate = params
    return b"\x00" * int(rate * seconds) * width * ch


def _concat_wavs(clips, target: Path) -> Path:
    """按序拼接；clips 元素可以是 path，也可以是 (path, 后面补的静音秒数)。"""
    import wave
    data = []
    params = None
    for item in clips:
        path, gap = (item if isinstance(item, tuple) else (item, 0.0))
        if not path or not Path(path).exists():
            continue
        with wave.open(str(path), "rb") as w:
            if params is None:
                params = (w.getnchannels(), w.getsampwidth(), w.getframerate())
            data.append(w.readframes(w.getnframes()))
        if gap > 0 and params:
            data.append(_silence_bytes(gap, params))
    if params is None:
        return _silence(target, 1.0)
    with wave.open(str(target), "wb") as w:
        w.setnchannels(params[0])
        w.setsampwidth(params[1])
        w.setframerate(params[2])
        for d in data:
            w.writeframes(d)
    return target
