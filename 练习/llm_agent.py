r"""第 2 段第 1 课：单轮工具调用 —— 模型不自己查数据，只“点名”工具；程序替它执行，再把结果喂回去。
跑法（mock 要在另一个窗口开着）：
    .\.venv\Scripts\python.exe 练习\llm_agent.py
"""
import json
import sys
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))          # 让 练习/ 下也能 import common.*
from common.ai_case import _get_setting

MOCK_URL = "http://127.0.0.1:5000"

# 给模型看的“工具菜单”：名字、描述、参数 JSON Schema
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_product",
            "description": "按商品 id 查询一件商品的名称、价格、库存",
            "parameters": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer", "description": "商品 id"},
                },
                "required": ["id"],
            },
        },
    }
]


def call_llm(messages):
    """调一次模型，返回 choices[0].message 整个对象（不是 content）。"""
    key = (_get_setting("LLM_API_KEY") or "").strip()
    if not key:
        sys.exit("找不到 LLM_API_KEY")
    base_url = (_get_setting("LLM_BASE_URL") or "https://api.deepseek.com").rstrip("/")
    model = _get_setting("LLM_MODEL") or "deepseek-chat"

    payload = {
        "model": model,
        "messages": messages,
        "tools": TOOLS,                 # ← 本轮关键：把工具清单带上
        "tool_choice": "auto",          # 让模型自己决定调不调、调哪个
        "temperature": 0,
    }
    resp = requests.post(
        f"{base_url}/chat/completions",
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        json=payload,
        timeout=60,
    )
    if resp.status_code != 200:
        print("请求失败 HTTP", resp.status_code, resp.text[:500])
        sys.exit(1)
    return resp.json()["choices"][0]["message"]


def main():
    messages = [{"role": "user", "content": "帮我查一下 id=1 的商品价格和库存"}]

    # 第 1 次：模型应该“点名”工具，而不是直接回答
    msg = call_llm(messages)
    print("第一次返回 content:", msg.get("content"))
    print("第一次返回 tool_calls:", msg.get("tool_calls"))

    tool_calls = msg.get("tool_calls") or []
    if not tool_calls:
        print("模型没调工具，直接回答了:", msg.get("content"))
        return

    tc = tool_calls[0]
    name = tc["function"]["name"]
    args = json.loads(tc["function"]["arguments"])   # arguments 是 JSON 字符串
    print("模型点名:", name, args)

    # 程序替它执行：按 name 选对应的本地动作
    if name == "get_product":
        r = requests.get(f"{MOCK_URL}/products/{args['id']}", timeout=10)
        print("工具执行:", r.status_code, r.text)
        tool_result = r.json()
    else:
        tool_result = {"error": f"unknown tool: {name}"}

    # 回填对话：assistant（带 tool_calls）→ tool（带 tool_call_id 和结果）
    messages.append(msg)
    messages.append({
        "role": "tool",
        "tool_call_id": tc["id"],
        "content": json.dumps(tool_result, ensure_ascii=False),
    })

    # 第 2 次：模型拿着工具结果生成最终回答
    final = call_llm(messages)
    print("最终回答:", final.get("content"))
    assert "99" in final["content"], f"回答里没有价格 99: {final.get('content')}"
    print("验收通过：模型引用了工具返回的数据")


if __name__ == "__main__":
    main()
