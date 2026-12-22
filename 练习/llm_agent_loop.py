r"""第 2 段第 2 课：多工具 Agent 循环。
模型自己决定调哪个工具、调几次；程序执行并把结果回填，最多 5 步防死循环。
跑法（mock 要在另一个窗口开着，且 id=1 的商品在）：
    .\.venv\Scripts\python.exe 练习\llm_agent_loop.py
"""
import json
import sys
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from common.ai_case import _get_setting

MOCK_URL = "http://127.0.0.1:5000"
MAX_STEPS = 5

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_product",
            "description": "按商品 id 查询一件商品的名称、价格、库存",
            "parameters": {
                "type": "object",
                "properties": {"id": {"type": "integer", "description": "商品 id"}},
                "required": ["id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_products",
            "description": "查询商品列表，可按名字关键字、价格区间过滤，可限制条数",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "名字关键字（模糊匹配），可不传"},
                    "price_min": {"type": "number", "description": "最低价（含），可不传"},
                    "price_max": {"type": "number", "description": "最高价（含），可不传"},
                    "limit": {"type": "integer", "description": "最多返回几条，可不传"},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_product",
            "description": "创建一个新商品，成功返回 201 和带 id 的商品信息；参数不合法返回 400",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "商品名，非空"},
                    "price": {"type": "number", "description": "价格，0 < price <= 100000"},
                    "stock": {"type": "integer", "description": "库存，非负整数，可不传默认 0"},
                    "category": {"type": "string", "enum": ["electronics", "clothing", "food"], "description": "分类"},
                },
                "required": ["name", "price", "category"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "delete_product",
            "description": "按商品 id 删除商品；不存在返回 404",
            "parameters": {
                "type": "object",
                "properties": {"id": {"type": "integer", "description": "要删除的商品 id"}},
                "required": ["id"],
            },
        },
    },
]


def call_llm(messages):
    """调一次模型，返回 choices[0].message 整个对象。"""
    key = (_get_setting("LLM_API_KEY") or "").strip()
    if not key:
        sys.exit("找不到 LLM_API_KEY")
    base_url = (_get_setting("LLM_BASE_URL") or "https://api.deepseek.com").rstrip("/")
    model = _get_setting("LLM_MODEL") or "deepseek-chat"

    payload = {
        "model": model,
        "messages": messages,
        "tools": TOOLS,
        "tool_choice": "auto",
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


def execute_tool(name, args):
    """按模型点名的 name/args 真的去调 mock，返回 (状态码, 响应体 dict)。"""
    try:
        if name == "get_product":
            r = requests.get(f"{MOCK_URL}/products/{args['id']}", timeout=10)
        elif name == "list_products":
            params = {k: args[k] for k in ("name", "price_min", "price_max", "limit")
                      if k in args and args[k] is not None}
            r = requests.get(f"{MOCK_URL}/products", params=params, timeout=10)
        elif name == "create_product":
            body = {k: args[k] for k in ("name", "price", "stock", "category")
                    if k in args and args[k] is not None}
            r = requests.post(f"{MOCK_URL}/products", json=body, timeout=10)
        elif name == "delete_product":
            r = requests.delete(f"{MOCK_URL}/products/{args['id']}", timeout=10)
        else:
            return 400, {"error": f"unknown tool: {name}"}
    except (requests.RequestException, KeyError) as e:
        return 0, {"error": f"工具执行异常: {type(e).__name__}: {e}"}
    return r.status_code, r.json()


def run_agent(task, max_steps=MAX_STEPS):
    """Agent 循环：调模型 → 没工具调用就结束；有就执行、回填、继续。返回 (final, trace)。"""
    messages = [{"role": "user", "content": task}]
    trace = []

    for step in range(1, max_steps + 1):
        msg = call_llm(messages)
        tool_calls = msg.get("tool_calls") or []

        if not tool_calls:
            final = msg.get("content") or ""
            print(f"[第 {step} 步] 没有工具调用 → 停止循环")
            return final, trace

        print(f"[第 {step} 步] 模型点名 {len(tool_calls)} 个工具")
        messages.append(msg)                      # 先回填 assistant（含 tool_calls）
        for tc in tool_calls:
            name = tc["function"]["name"]
            raw_args = tc["function"]["arguments"] or "{}"
            try:
                args = json.loads(raw_args)
            except json.JSONDecodeError:
                args = {}
            status, body = execute_tool(name, args)
            trace.append({"step": step, "name": name, "args": args,
                          "status": status, "body": body})
            print(f"    -> {name} {args}  => HTTP {status} "
                  f"{json.dumps(body, ensure_ascii=False)[:160]}")
            messages.append({
                "role": "tool",
                "tool_call_id": tc["id"],
                "content": json.dumps({"status": status, "body": body}, ensure_ascii=False),
            })

    print(f"达到最大步数 {max_steps}，强制停止")
    return None, trace


def main():
    task = (
        "帮我做三件事："
        "1) 查 id=1 的商品价格；"
        "2) 创建一个商品：name 叫 agent-cheap、price 比 id=1 的价格便宜 10、stock 为 3、category 为 electronics；"
        "3) 列出价格低于 100 的商品名字。"
        "请调用工具完成，最后用中文汇总。"
    )
    final, trace = run_agent(task)

    print("=" * 40)
    print("工具调用轨迹（model 说什么不算数，这里才算）:")
    for t in trace:
        print(f"  step {t['step']}: {t['name']} {t['args']} -> {t['status']}")

    print("最终回答:", final)
    assert len(trace) >= 3, f"工具调用次数不足: {len(trace)}"
    called = {t["name"] for t in trace}
    for need in ("get_product", "create_product", "list_products"):
        assert need in called, f"没有调到 {need}，实际调到: {called}"
    assert final and "agent-cheap" in final, f"最终回答没提到新商品: {final}"
    print("验收通过：多工具循环成功，3 类工具都调到了")


if __name__ == "__main__":
    main()
