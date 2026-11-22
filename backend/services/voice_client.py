"""语音合成客户端工厂：
- 硅基流动：POST /v1/audio/speech（CosyVoice2 / fish-speech），支持系统预置音色与
  用户上传音色（uri 形如 speech:名字:xxx），后者即"亲子声线克隆"的落点；
- 比赛网关：沿用参考代码 TTSGenerator 的 SSE 协议。
任何一路失败都由调用方退到 edge-tts，保证现场永远有人声。
"""

import os
from pathlib import Path

import requests

from backend.services.tts_client import TTSGenerator

# 系统预置音色（男女各四档，按绘本角色气质映射）
SF_VOICES = {
    "narrator": "FunAudioLLM/CosyVoice2-0.5B:claire",   # 温柔女声：主讲旁白
    "child": "FunAudioLLM/CosyVoice2-0.5B:diana",       # 欢快女声：小主角
    "boy": "FunAudioLLM/CosyVoice2-0.5B:david",         # 欢快男声
    "girl": "FunAudioLLM/CosyVoice2-0.5B:bella",        # 热情女声
    "male": "FunAudioLLM/CosyVoice2-0.5B:alex",         # 稳重男声
    "female": "FunAudioLLM/CosyVoice2-0.5B:anna",       # 稳重女声
}
SF_DEFAULT_VOICE = SF_VOICES["narrator"]
SF_MODEL = os.environ.get("TTS_MODEL", "FunAudioLLM/CosyVoice2-0.5B")

# 情绪 -> 语速：情绪只能靠参数表达，绝不能拼进待朗读文本
EMOTION_SPEED = {"excited": 1.08, "happy": 1.05, "sad": 0.92, "gentle": 0.96,
                 "兴奋期待的语气": 1.08, "开心明快的语气": 1.05,
                 "低落难过的语气": 0.92, "温柔安抚的语气": 0.96}


def _normalize_wav(path: Path):
    """服务端返回的是流式 WAV（头里长度字段不准），重写成标准 wav，
    否则后续用 wave 模块按帧拼接会算出荒谬的时长。
    转换失败必须把原文件还原，不能让音频凭空消失。"""
    import subprocess
    try:
        from backend.services.media import ffmpeg_available, ffmpeg_exe
        if not ffmpeg_available():
            return
        tmp = path.with_suffix(".raw.wav")
        path.replace(tmp)
        try:
            subprocess.run([ffmpeg_exe(), "-y", "-i", str(tmp),
                            "-ar", "16000", "-ac", "1", str(path)],
                           check=True, capture_output=True, timeout=60)
            ok = path.exists() and path.stat().st_size > 1024
        except Exception:
            ok = False
        if ok:
            # 保留 .raw.wav 不删除：逐页 unlink 累计 50 次会触发平台
            # safe-delete 批量删除保护，把整条生成链杀掉（见 voice._edge_tts）。
            return
        else:                      # 还原原始音频，宁可头不准也别丢内容
            tmp.replace(path)
    except Exception:
        pass


class SiliconFlowTTS:
    """硅基流动语音合成：一次请求出整段音频（wav，16k 单声道便于后续拼接）。"""

    def __init__(self, api_url, api_key, model=SF_MODEL, voice=SF_DEFAULT_VOICE):
        # 兼容三种写法：完整 .../v1/audio/speech、.../v1、裸域名
        root = (api_url or "https://api.siliconflow.cn/v1").rstrip("/")
        if not root.endswith("/audio/speech"):
            if not root.endswith("/v1"):
                root += "/v1"
            root += "/audio/speech"
        self.url = root
        self.base_root = root[: -len("/audio/speech")].rstrip("/")
        self.api_key = api_key
        self.headers = {"Authorization": f"Bearer {api_key}",
                        "Content-Type": "application/json"}
        self.model = model
        self.voice = voice

    def with_voice(self, voice: str):
        """按角色切换音色（也接受 speech:xxx 形式的用户克隆音色 uri）。"""
        return SiliconFlowTTS(self.base_root, self.api_key, self.model,
                              voice or self.voice)

    def infer_text(self, text, output_file=None, lang="cn", emotion="", speed=None):
        payload = {
            "model": self.model,
            "input": text,
            "voice": self.voice,
            "response_format": "wav",
            "sample_rate": 16000,
            "stream": False,
            "speed": speed or EMOTION_SPEED.get(emotion, 1.0),
        }
        # 重要：硅基流动 /v1/audio/speech 没有 instruct 字段，情绪不能写进 input。
        # 早期版本把 "用X语气说：" 拼进正文，结果被原样朗读出来（"用温柔安抚的语气说…"）。
        # 现在情绪一律走参数通道（语速 + 音色 + 句末韵律），只有显式开启
        # TTS_EMOTION_INSTRUCT=1 且模型确实支持自然语言指令时才拼前缀。
        if emotion and os.environ.get("TTS_EMOTION_INSTRUCT", "0") == "1":
            payload["input"] = f"用{emotion}的语气说：{text}"
        try:
            resp = requests.post(self.url, headers=self.headers, json=payload,
                                 timeout=90)
            if resp.status_code != 200:
                print(f"[tts] 合成失败 HTTP {resp.status_code}: {resp.text[:160]}")
                return False
            if not resp.content:
                return False
            out = Path(output_file)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(resp.content)
            _normalize_wav(out)
            return out.exists() and out.stat().st_size > 1024
        except Exception as e:
            print(f"[tts] 合成异常: {e}")
            return False

    @staticmethod
    def upload_voice(api_key, audio_path, custom_name, transcript=""):
        """上传参考音频注册音色（亲子声线克隆）：返回 uri，失败返回 None。"""
        url = "https://api.siliconflow.cn/v1/uploads/audio/voice"
        headers = {"Authorization": f"Bearer {api_key}"}
        try:
            _ext = Path(audio_path).suffix.lower()
            _mime = {".wav": "audio/wav", ".mp3": "audio/mpeg",
                     ".pcm": "audio/pcm", ".opus": "audio/ogg"}.get(_ext, "audio/mpeg")
            with open(audio_path, "rb") as f:
                files = {"file": (Path(audio_path).name, f, _mime)}
                data = {"model": SF_MODEL, "customName": custom_name,
                        "text": transcript or "这是一段伴读的声音。"}
                resp = requests.post(url, headers=headers, files=files,
                                    data=data, timeout=120)
            if resp.status_code != 200:
                print(f"[tts] 音色注册失败 HTTP {resp.status_code}: {resp.text[:160]}")
                return None
            return (resp.json() or {}).get("uri")
        except Exception as e:
            print(f"[tts] 音色注册异常: {e}")
            return None


def create_tts_generator(api_url, api_key="", model=SF_MODEL):
    """按端点自动选协议；未配置时返回 None（调用方走 edge-tts）。"""
    if not api_url:
        return None
    if "siliconflow" in api_url.lower():
        return SiliconFlowTTS(api_url, api_key, model)
    return TTSGenerator(api_url, "", [])


def voice_for_role(role: str) -> str:
    """角色名 -> 预置音色（按常见绘本角色气质粗分）。"""
    r = (role or "").strip()
    if r in SF_VOICES:
        return SF_VOICES[r]
    if r in ("narrator", "旁白", " narrator"):
        return SF_VOICES["narrator"]
    if any(k in r for k in ("爸", "叔叔", "爷爷", "先生", "熊", "狮", "虎", "龙")):
        return SF_VOICES["male"]
    if any(k in r for k in ("妈", "阿姨", "奶奶", "小姐", "兔", "猫", "鹿")):
        return SF_VOICES["female"]
    return SF_VOICES["child"]
