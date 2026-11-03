"""语音识别客户端（创新点⑤低延迟交互的入口）。

云端走硅基流动 SenseVoice（OpenAI 兼容的 /v1/audio/transcriptions）；
端点未配置时返回 None，前端退到浏览器原生识别，功能不中断。

浏览器录音是 webm/ogg，这里统一先用 ffmpeg 转成 16k 单声道 wav 再送识别，
避免服务端因容器格式不认而报错。
"""

import subprocess
from pathlib import Path
from typing import Optional

import requests

SF_ASR_MODEL = "FunAudioLLM/SenseVoiceSmall"
SF_ASR_URL = "https://api.siliconflow.cn/v1/audio/transcriptions"


def _normalize(src: str, dst: str) -> bool:
    """任意音频 -> 16k 单声道 wav。失败返回 False。"""
    try:
        from backend.services.media import ffmpeg_exe, ffmpeg_available
        if not ffmpeg_available():
            return False
        subprocess.run([ffmpeg_exe(), "-y", "-i", str(src), "-ar", "16000",
                        "-ac", "1", str(dst)], check=True,
                       capture_output=True, timeout=120)
        return Path(dst).exists() and Path(dst).stat().st_size > 1024
    except Exception:
        return False


class SiliconFlowASR:
    def __init__(self, api_url: str = SF_ASR_URL, api_key: str = "",
                 model: str = SF_ASR_MODEL):
        self.url = api_url
        self.headers = {"Authorization": f"Bearer {api_key}"}
        self.model = model

    def transcribe(self, audio_path: str) -> Optional[str]:
        wav = audio_path if str(audio_path).lower().endswith(".wav") \
            else str(Path(audio_path).with_suffix(".norm.wav"))
        if wav != audio_path and not _normalize(audio_path, wav):
            return None
        try:
            with open(wav, "rb") as f:
                resp = requests.post(
                    self.url, headers=self.headers,
                    files={"file": (Path(wav).name, f, "audio/wav")},
                    data={"model": self.model}, timeout=60)
            if resp.status_code != 200:
                print(f"[asr] 识别失败 HTTP {resp.status_code}: {resp.text[:160]}")
                return None
            return (resp.json().get("text") or "").strip() or None
        except Exception as e:
            print(f"[asr] 识别异常: {e}")
            return None


def create_asr(api_url: str, api_key: str, model: str = SF_ASR_MODEL):
    """按端点选择实现；未配置返回 None（由调用方降级）。"""
    if not api_url:
        return None
    return SiliconFlowASR(api_url, api_key, model)
