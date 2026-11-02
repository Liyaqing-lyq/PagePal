"""ASR 封装：WebSocket 流式识别 + VAD 断句。
真实服务由环境变量 ASR_WS_SERVER_URL 提供；本模块只做连接管理与句级回调，
前端音频经服务端转发，避免浏览器直连密钥。"""

import json
from typing import Callable, Optional


class StreamASR:
    """连到 ASR WebSocket 服务的会话。on_final(text) 在断句时回调。"""

    def __init__(self, on_final: Callable[[str], None]):
        import websockets
        self._ws_mod = websockets
        self.on_final = on_final
        self._ws = None

    async def open(self):
        from backend import config
        self._ws = await self._ws_mod.connect(config.asr_ws_server_url)
        await self._send({"command": "start", "format": "pcm_16k"})

    async def feed(self, chunk: bytes):
        if self._ws:
            await self._ws.send(chunk)

    async def listen(self):
        """接收识别结果流；is_end 的增量拼成句后回调 on_final。"""
        if not self._ws:
            return
        async for msg in self._ws:
            data = json.loads(msg)
            if data.get("is_final"):
                text = (data.get("text") or "").strip()
                if text:
                    self.on_final(text)

    async def close(self):
        if self._ws:
            await self._send({"command": "stop"})
            await self._ws.close()
            self._ws = None

    async def _send(self, obj):
        if self._ws:
            await self._ws.send(json.dumps(obj, ensure_ascii=False))
