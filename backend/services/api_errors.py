"""把上游模型服务返回的错误响应翻译成一句能看懂的话。

OpenAI 兼容接口在额度不足 / 鉴权失败 / 限流时不会返回 ``choices``，
而是返回这种结构：

    {"code": 30001, "message": "Sorry, your account balance is insufficient", "data": null}

各客户端原先统一报「缺少 'choices' 字段」，看起来像解析 bug，实际是账号侧的问题，
排查时很容易跑偏。这里统一识别并给出人话 + 处理建议，并做日志去重
（余额不足会被每一页、每一次识别都触发，不去重日志直接刷屏）。

用法：
    from backend.services import api_errors
    msg = api_errors.report(payload, tag="vlm")   # 打印一次（含去重），返回人话；不像错误则返回 None
"""

import json
import time

# 同一类上游错误，60 秒内只打一行日志，其余折叠成计数
_WARN_INTERVAL = 60.0
_last_warn = {}  # kind -> (时间, 被折叠的次数)

_CHARGE_URL = "https://cloud.siliconflow.cn/account/charge"

_BALANCE_WORDS = ("insufficient", "balance", "quota", "arrears", "credit",
                  "payment required", "余额", "欠费", "配额", "额度")
_AUTH_WORDS = ("unauthorized", "authentication", "invalid api key", "invalid_api_key",
               "api key", "token is invalid", "鉴权", "认证", "令牌无效")
_RATE_WORDS = ("rate limit", "too many requests", "rate_limit", "频率", "限流", "并发")


def _message_of(payload) -> str:
    """从各种错误结构里挖出一句 message。"""
    if not isinstance(payload, dict):
        return ""
    for key in ("message", "msg", "detail", "error_msg", "error_description"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    err = payload.get("error")
    if isinstance(err, str) and err.strip():
        return err.strip()
    if isinstance(err, dict):
        return _message_of(err)
    return ""


def _code_of(payload):
    if not isinstance(payload, dict):
        return ""
    for key in ("code", "error_code", "status_code", "type"):
        val = payload.get(key)
        if val not in (None, "", 0, "0"):
            return val
    err = payload.get("error")
    if isinstance(err, dict):
        return _code_of(err)
    return ""


def describe(payload) -> str:
    """返回人话错误；能确定不是错误响应（有 choices）时返回空串。"""
    if isinstance(payload, dict) and payload.get("choices"):
        return ""
    msg = _message_of(payload)
    code = _code_of(payload)
    low = msg.lower()
    tag = f"code {code}）" if code != "" else "无 code）"

    if any(w in low for w in _BALANCE_WORDS):
        return (f"上游账号余额不足（{tag}：{msg}。"
                f"去 {_CHARGE_URL} 充值，充完直接重试，不用重启服务")
    if any(w in low for w in _AUTH_WORDS):
        return (f"上游 API Key 无效或已过期（{tag}：{msg}。"
                "检查 .env 里对应的 *_API_KEY / *_URL 是否配对")
    if any(w in low for w in _RATE_WORDS):
        return f"触发上游限流（{tag}：{msg}。稍等几秒再试，或降低并发"
    if msg:
        return f"上游返回错误（{tag}：{msg}"
    return ""


def report(payload, tag: str = "api", dedupe: bool = True) -> str:
    """describe + 打日志（同类错误按时间窗折叠）。返回人话错误，无错误返回空串。"""
    msg = describe(payload)
    if not msg:
        return ""
    kind = msg.split("（")[0]  # "上游账号余额不足" 等
    now = time.time()
    last = _last_warn.get(kind)
    if dedupe and last and now - last[0] < _WARN_INTERVAL:
        _last_warn[kind] = (last[0], last[1] + 1)
        return msg
    times = f"（同类错误过去 {_WARN_INTERVAL:.0f}s 内又出现 {last[1]} 次）" if last and last[1] else ""
    _last_warn[kind] = (now, 0)
    print(f"❌ [{tag}] {msg}{times}", flush=True)
    return msg


def dump(payload, limit: int = 400) -> str:
    """把原始响应压成一行，方便贴在异常里。"""
    try:
        text = json.dumps(payload, ensure_ascii=False)
    except Exception:
        text = str(payload)
    return text[:limit]
