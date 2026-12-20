r"""第一次调大模型：从环境变量取 key → 发一个问题 → 打印回答。

Key 永远只从环境变量读（os.environ），不写进代码、不进 git、不打日志。
环境变量（用户级，已配置）：LLM_API_KEY / LLM_MODEL / LLM_BASE_URL
跑法：.\.venv\Scripts\python.exe 练习\llm_hello.py
"""
import os
import sys

import requests


def _get_setting(name, default=None):
    """读配置：先用环境变量；Windows 下环境变量没生效时，去「用户级环境变量」注册表兜底。

    为什么要兜底：环境变量是在本窗口启动之后才写入的（没广播），
    老窗口的进程环境还是旧的，os.environ 读不到；用户级注册表里其实已经有值了。
    """
    value = os.environ.get(name)
    if value:
        return value
    if os.name == "nt":
        try:
            import winreg  # 只在 Windows 上存在；正式项目请只靠环境变量
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Environment") as k:
                value, _ = winreg.QueryValueEx(k, name)
                return value
        except OSError:
            pass
    return default


def main():
    # 1) 取配置：缺 key 直接退出，给一句能看懂的话
    key = (_get_setting("LLM_API_KEY") or "").strip()
    if not key:
        sys.exit("找不到 LLM_API_KEY：当前窗口环境变量没有，用户级环境变量里也没有")

    base_url = (_get_setting("LLM_BASE_URL") or "https://api.deepseek.com").rstrip("/")
    model = _get_setting("LLM_MODEL") or "deepseek-chat"

    # 2) 拼请求：OpenAI 兼容格式 = POST {base_url}/chat/completions
    url = f"{base_url}/chat/completions"
    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": model,
        "messages": [
            {"role": "user", "content": "用一句话介绍 HTTP 200 和 404 的区别"},
        ],
    }

    # 3) 发请求：timeout 必须给，不然后端卡住脚本也跟着卡死
    resp = requests.post(url, headers=headers, json=payload, timeout=30)

    # 4) 先看状态码；非 200 打原始响应，方便定位 401/400/404
    print("HTTP", resp.status_code)
    if resp.status_code != 200:
        print("请求失败，原始响应：", resp.text[:500])
        return

    data = resp.json()
    print("model:", data.get("model"))
    print("回答:", data["choices"][0]["message"]["content"])
    print("tokens:", data.get("usage"))


if __name__ == "__main__":
    main()
