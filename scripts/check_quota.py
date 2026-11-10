"""开屏前体检：确认每个上游 Key 到底通不通、余额够不够。

背景：硅基流动余额耗尽时，接口不返回 choices，只返回
``{"code": 30001, "message": "Sorry, your account balance is insufficient"}``（HTTP 402），
后端原来统一报「缺少 'choices' 字段」，看起来像解析 bug，实际是账号欠费。
这个脚本用最小请求（1 个 token）把真实原因打出来，不烧钱。

用法（项目根目录）：
    python -m scripts.check_quota
"""

import sys
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from backend import config                      # noqa: E402  顺带加载 .env
from backend.services import api_errors         # noqa: E402

# (名称, 端点, Key, 探测用的模型)
# 探测统一走「聊天 + 1 token」：便宜、不触发图片/视频计费，错误信息也最直接。
PROBES = [
    ("文本 LLM", config.llm_url, config.llm_api_key, config.llm_model),
    # 硅基流动一把 Key 管所有模态（VL / 出图 / 图生视频 / TTS / ASR / 向量），
    # 所以只探一次，探测用最便宜的小文本模型，避免拉图花钱。
    ("硅基流动钱包（VL/出图/图生视频/TTS/ASR/向量共用）",
     config.image_analysis_url, config.image_api_key, "Qwen/Qwen2.5-7B-Instruct"),
]


def _mask(key: str) -> str:
    return f"{key[:6]}...{key[-4:]}" if key and len(key) > 12 else "(未配置)"


def probe(name: str, url: str, key: str, model: str) -> bool:
    """返回 True 表示可用。"""
    if not url or not key or "xxxx" in key or "xxxx" in url:
        print(f"  {name}\n    ✗ 未配置（.env 缺 URL 或 KEY），相关功能会走降级或直接不可用")
        return False
    if "chat/completions" not in url:
        print(f"  {name}\n    - 跳过：端点不是 chat/completions（{url}）")
        return True
    try:
        r = requests.post(url, timeout=30,
                          headers={"Authorization": f"Bearer {key}",
                                   "Content-Type": "application/json"},
                          json={"model": model, "max_tokens": 1,
                                "messages": [{"role": "user", "content": "hi"}]})
    except Exception as e:
        print(f"  {name}\n    ✗ 请求失败：{e}")
        return False

    if r.status_code == 200:
        print(f"  {name}\n    ✓ 正常（模型 {model}，Key {_mask(key)}）")
        return True

    try:
        body = r.json()
    except Exception:
        body = {"message": r.text[:200]}
    hint = api_errors.describe(body) or f"HTTP {r.status_code} {api_errors.dump(body, 200)}"
    print(f"  {name}\n    ✗ {hint}")
    return False


def main() -> int:
    print("上游体检（每个探测只花 1 个 token）\n")
    results = [probe(*p) for p in PROBES]
    print()
    if all(results):
        print("全部正常，可以开屏。")
        return 0
    print("有服务不通。修好上面标 ✗ 的项之后直接重试，后端不用重启"
          "（Key 每次调用实时读取 .env 里的值）。")
    print("提示：余额不足就去 https://cloud.siliconflow.cn/account/charge 充值；"
          "\n      硅基流动的 VL、文生图、图生视频、TTS、ASR、向量检索共用同一个钱包，"
          "余额归零会一起失效。")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
