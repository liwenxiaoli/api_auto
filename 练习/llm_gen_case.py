r"""用大模型生成一条 JSON 用例草稿，再在本地跑校验器。

流程（一来一回）：
    规则 + 场景 → 发给模型 → 模型只回 JSON → json.loads → 逐项校验 → 合格/不合格

核心原则：模型只负责"起草"，能不能用由本地校验器说了算；
校验不过就丢掉（后面可以让它按报错重试），绝不"先入库再说"。
跑法：.\.venv\Scripts\python.exe 练习\llm_gen_case.py
"""
import json
import sys
import yaml
import requests

from llm_hello import _get_setting

# 你项目 asserter._assert_advanced 支持的高级断言运算符
ALLOWED_OPS = {"contains", "not_empty", "gt", "lt", "type", "length", "regex"}
ALLOWED_MARKS = {"smoke", "mock"}          # pytest.ini 里注册过的 mark
ALLOWED_METHODS = {"GET", "POST"}

SYSTEM_PROMPT = """你是接口测试用例生成器。
只输出一个 JSON 对象，不要任何解释文字，不要 markdown 代码块（不要 ``` ）。
字段清单（必须全部出现）：
- case: 字符串，用例名
- story: 字符串，可选
- marks: 字符串数组，只能从 ["smoke", "mock"] 里选
- request: 对象，含 method（"GET" 或 "POST"）、path（以 / 开头）、json（请求体对象）
- expect_status: 整数
- expect: 非空对象，key 是 jsonpath（以 $ 开头）或 @length / @not_empty，
  value 是 {运算符: 期望值}，运算符只能用 contains / not_empty / gt / lt / type / length / regex
"""

USER_PROMPT = """接口：POST /products
规则（来自 mock/app.py）：
- name 必填且非空
- price 必须是数字且 0 < price <= 100000
- stock 非负整数
- category 取值 electronics / clothing / food
场景：生成一条负向用例，price 传数字形式的字符串 "100"（不是数字类型）；期望状态码 400，并断言 error 字段包含 price。
样例 JSON：
{"case":"创建商品price超上限","story":"边界与异常输入","marks":["mock"],"request":{"method":"POST","path":"/products","json":{"name":"auto-max-${random_str(8)}","price":100001,"stock":10,"category":"electronics"}},"expect_status":400,"expect":{"$.error":{"contains":"price"}}}
"""


def normalize(obj):
    """对"结构字段"做安全规整（去首尾空白、方法转大写），返回改动说明列表。

    为什么只动这几个字段：
        method / path 是协议层写法，不可能是"故意带空格"；模型吐 " /products"、"post" 很常见。
        业务字段（name、price、expect 里的断言）一个字都不改——改业务数据等于替模型说谎。
    """
    notes = []
    req = obj.get("request") if isinstance(obj, dict) else None
    if isinstance(req, dict):
        method = req.get("method")
        if isinstance(method, str) and method != method.strip().upper():
            new = method.strip().upper()
            notes.append(f"request.method {method!r} -> {new!r}")
            req["method"] = new
        path = req.get("path")
        if isinstance(path, str) and path != path.strip():
            new = path.strip()
            notes.append(f"request.path {path!r} -> {new!r}")
            req["path"] = new
    return notes


def validate_case(obj):
    """校验模型给的用例草稿，返回"问题列表"；空列表 = 合格。"""
    problems = []

    # ① 顶层必须是对象
    if not isinstance(obj, dict):
        return [f"顶层不是 JSON 对象，而是 {type(obj).__name__}"]

    # ② 必备字段齐全
    for key in ("case", "marks", "request", "expect_status", "expect"):
        if key not in obj:
            problems.append(f"缺少必备字段: {key}")

    # ③ 每个字段的类型 / 取值是否合法
    if not isinstance(obj.get("case"), str) or not obj.get("case", "").strip():
        problems.append("case 必须是非空字符串")

    marks = obj.get("marks")
    if not isinstance(marks, list) or not marks:
        problems.append("marks 必须是非空数组")
    else:
        bad = [m for m in marks if m not in ALLOWED_MARKS]
        if bad:
            problems.append(f"marks 有非法值 {bad}，只允许 {sorted(ALLOWED_MARKS)}")

    req = obj.get("request")
    if not isinstance(req, dict):
        problems.append("request 必须是对象")
    else:
        if req.get("method") not in ALLOWED_METHODS:
            problems.append(f"request.method 非法: {req.get('method')!r}")
        path = req.get("path")
        if not isinstance(path, str) or not path.startswith("/"):
            problems.append(f"request.path 非法（必须以 / 开头）: {path!r}")

    status = obj.get("expect_status")
    if isinstance(status, bool) or not isinstance(status, int):
        problems.append(f"expect_status 必须是整数，实际 {status!r}")

    # ④ expect 不能空（没有断言的用例 = 假绿），运算符必须在白名单里
    expect = obj.get("expect")
    if not isinstance(expect, dict) or not expect:
        problems.append("expect 必须是非空对象（没有断言等于没测）")
    else:
        for expr, want in expect.items():
            if not isinstance(expr, str) or not (expr.startswith("$") or expr.startswith("@")):
                problems.append(f"expect 的 key 不是合法断言表达式（$ 或 @ 开头）: {expr!r}")
            if isinstance(want, dict):
                if not want:
                    problems.append(f"expect[{expr!r}] 是空对象")
                for op in want:
                    if op not in ALLOWED_OPS:
                        problems.append(f"expect[{expr!r}] 用了不支持的运算符 {op!r}")

    return problems


def main():
    # 1) 读配置（和 llm_hello 同一套）
    key = (_get_setting("LLM_API_KEY") or "").strip()
    if not key:
        sys.exit("找不到 LLM_API_KEY（环境变量和用户级注册表里都没有）")
    base_url = (_get_setting("LLM_BASE_URL") or "https://api.deepseek.com").rstrip("/")
    model = _get_setting("LLM_MODEL") or "deepseek-chat"

    # 2) 拼请求：system 定规矩，user 给任务
    url = f"{base_url}/chat/completions"
    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": USER_PROMPT},
        ],
        "response_format": {"type": "json_object"},  # 要求返回合法 JSON（仍需本地 json.loads）
        "temperature": 0,                            # 尽量稳定，别每次都换花样
    }

    # 3) 发请求 + 基本状态码检查
    resp = requests.post(url, headers=headers, json=payload, timeout=60)
    print("HTTP", resp.status_code)
    if resp.status_code != 200:
        print("请求失败，原始响应：", resp.text[:500])
        return

    data = resp.json()
    raw = data["choices"][0]["message"]["content"]
    print("--- 模型原文 ---")
    print(raw)

    # 4) 第一关：文本必须是能解析的 JSON
    try:
        obj = json.loads(raw)
    except json.JSONDecodeError as e:
        print("不合格：不是合法 JSON ->", e)
        return

    # 5) 温和规范化：只修 method/path 这种结构字段，业务字段一个字不改
    fixes = normalize(obj)
    if fixes:
        print("已规范化：")
        for f in fixes:
            print("  -", f)

    # 6) 第二关：结构 / 类型 / 白名单
    problems = validate_case(obj)
    if problems:
        print("校验结果：不合格")
        for p in problems:
            print("  -", p)
    else:
        print("校验结果：合格")
        print(json.dumps(obj, ensure_ascii=False, indent=2))
        print("--- YAML 片段 ---")
        print(yaml.safe_dump([obj], allow_unicode=True, sort_keys=False))

if __name__ == "__main__":
    main()
