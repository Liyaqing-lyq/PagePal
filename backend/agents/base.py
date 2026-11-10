"""LLM 调用基类：OpenAI 兼容接口 + 结构化输出重试。
在参考代码 text_agent_base 的基础上整理：修掉历史截断的 bug、支持 JSON 强校验。"""

import json
import time
from typing import Callable, Optional

import requests

from backend import config
from backend.services import api_errors


class LLMClient:
    def __init__(self, model: Optional[str] = None, system_prompt: Optional[str] = None,
                 track_history: bool = False):
        self.url = config.llm_url
        self.model = model or config.llm_model
        self.headers = {
            "Authorization": f"Bearer {config.llm_api_key}",
            "Content-Type": "application/json",
        }
        self.system_prompt = system_prompt
        self.track_history = track_history
        self.history: list = []
        if system_prompt:
            self.history = [{"role": "system", "content": system_prompt}]

    def _payload(self, prompt: str, temperature: float, max_new_token: int, top_p: float) -> str:
        self.history.append({"role": "user", "content": prompt})
        return json.dumps({
            "model": self.model,
            "temperature": temperature,
            "max_new_tokens": max_new_token,
            "top_p": top_p,
            "messages": self.history,
        }, ensure_ascii=False)

    def call(self, prompt: str, top_p: float = 0.95, max_new_token: int = 1024,
             temperature: float = 0.8, max_try: int = 3,
             success_check: Optional[Callable] = None) -> tuple:
        """返回 (text, ok)。success_check 返回 False 会带错误重试。"""
        response, ok = None, False
        for _ in range(max_try):
            try:
                raw = requests.post(self.url, headers=self.headers,
                                    data=self._payload(prompt, temperature, max_new_token, top_p),
                                    timeout=120)
                response = raw.json()
                if "choices" not in response:
                    # 余额不足 / Key 失效 / 限流时上游不返回 choices，重试只会刷日志
                    hint = api_errors.report(response, tag="llm")
                    if hint:
                        response, ok = None, False
                        break
                    raise ValueError(f"响应格式异常: {api_errors.dump(response)}")
                text = response["choices"][0]["message"]["content"]
                if success_check is None or success_check(text):
                    if self.track_history:
                        self.history.append({"role": "assistant", "content": text})
                    response, ok = text, True
                    break
            except Exception as e:  # 网络抖动 / JSON 断裂等，重试
                print(f"[llm] 调用失败重试: {e}")
                time.sleep(1)
        self._trim_history()
        return response, ok

    def call_json(self, prompt: str, schema_hint: str = "", **kwargs):
        """要求模型输出 JSON，带 ```json 包裹容错解析。"""
        if schema_hint:
            prompt = f"{prompt}\n\n只输出 JSON，结构如下：\n{schema_hint}"

        def _valid(text: str):
            try:
                _parse_json_block(text)
                return True
            except Exception:
                return False

        text, ok = self.call(prompt, success_check=_valid, temperature=0.4, **kwargs)
        if not ok:
            return None
        return _parse_json_block(text)

    def _trim_history(self):
        if not self.track_history:
            self.history = self.history[:1] if self.system_prompt else []


def _parse_json_block(text: str):
    text = text.strip()
    if text.startswith("```"):
        text = text.split("```")[1]
        if text.startswith("json"):
            text = text[4:]
    return json.loads(text.strip())


# 兼容旧模块（story_writer 等）的类名
Gemini3ProAgent = LLMClient
