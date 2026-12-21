"""AI 用例生成：提示词 + 调模型 + 规范化 + 校验。平台与脚本共用。

原则：模型只负责起草；能不能用由本地确定性校验器说了算。
设计：
  - generate_case() 永远返回一个字典，不把异常抛给接口层（平台要稳定，不能因模型挂了变 500）
  - validate_case() 返回 problems 列表（空 = 合格），只读不改
  - normalize() 只修 method/path 这种协议字段，业务字段一个字不改
"""
import json
import os
import re
from pathlib import Path

import requests
import yaml

# 白名单：抄自项目真实规则（改了项目要同步改这里）
ALLOWED_OPS = {"contains", "not_empty", "gt", "lt", "type", "length", "regex"}  # asserter._assert_advanced
ALLOWED_MARKS = {"smoke", "regression", "mock"}  # pytest.ini markers
ALLOWED_METHODS = {"GET", "POST"}

SYSTEM_PROMPT = """你是接口测试用例生成器。
只输出一个 JSON 对象，不要任何解释文字，不要 markdown 代码块（不要 ``` ）。
字段清单（必须全部出现）：
- case: 字符串，用例名
- story: 字符串，可选
- marks: 字符串数组，只能从 ["smoke", "regression", "mock"] 里选
- request: 对象，含 method（"GET" 或 "POST"）、path（以 / 开头）、json（请求体对象）
- expect_status: 整数
- expect: 非空对象，key 是 jsonpath（以 $ 开头）或 @length / @not_empty，
  value 是 {运算符: 期望值}，运算符只能用 contains / not_empty / gt / lt / type / length / regex
补充约束：
- path 只能用接口规则里给出的接口，不要编造新接口、新字段；case 名不要照抄常见用例名
- @length 的值是整数（如 "@length": 1）；@not_empty 的值是 true/false（不要写成 {"not_empty": true}）
"""

# 样例只作"格式示范"，不要让模型照抄取值
SAMPLE_JSON = (
    '{"case":"创建商品price超上限","story":"边界与异常输入","marks":["mock"],'
    '"request":{"method":"POST","path":"/products","json":{"name":"auto-max-${random_str(8)}",'
    '"price":100001,"stock":10,"category":"electronics"}},"expect_status":400,'
    '"expect":{"$.error":{"contains":"price"}}}'
)


def _get_setting(name, default=None):
    """读配置：先用环境变量；Windows 下环境变量没生效时，去用户级注册表兜底。

    兜底只是本机开发用（老窗口没刷新环境变量）；Linux/CI 只靠环境变量。
    """
    value = os.environ.get(name)
    if value:
        return value
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Environment") as k:
                value, _ = winreg.QueryValueEx(k, name)
                return value
        except OSError:
            pass
    return default


def build_prompt(rules, scene):
    """把接口规则 + 场景拼成 user prompt。

    不用 "...{rules}...".format()：样例 JSON 里全是花括号，会被当占位符报 KeyError；
    直接字符串拼接最稳。
    """
    rules_text = (rules or "").strip() or "（未提供规则，按常见 REST 接口的参数校验推断）"
    scene_text = (scene or "").strip() or "生成一条边界值用例"
    return (
        "接口规则：\n" + rules_text + "\n"
        "场景：\n" + scene_text + "\n"
        "样例 JSON（只作格式示范，取值请按上面的规则和场景重新生成）：\n" + SAMPLE_JSON
    )


# ── 项目的"已知事实"：从 data/*.yaml 读出来当白名单依据（防模型瞎编接口/重复用例）──
_DATA_DIR = Path(__file__).resolve().parent.parent / "data"


def _path_key(path):
    """把路径归一成"接口模板"：/products/123 -> /products/<num>，/products/${id} -> /products/<var>。"""
    path = re.sub(r"\$\{[^}]+\}", "<var>", path)
    return re.sub(r"\d+", "<num>", path)


def _iter_yaml_cases():
    """遍历 data/*.yaml 里的所有用例（读坏的文件跳过，别让校验器崩）。"""
    for f in sorted(_DATA_DIR.glob("*.yaml")):
        try:
            cases = yaml.safe_load(f.read_text(encoding="utf-8")) or []
        except Exception:
            continue
        if not isinstance(cases, list):
            continue
        for c in cases:
            if isinstance(c, dict):
                yield f.name, c


def _known_path_keys():
    """已有用例用过的接口模板集合。"""
    keys = set()
    for _, c in _iter_yaml_cases():
        req = c.get("request")
        p = req.get("path") if isinstance(req, dict) else None
        if isinstance(p, str) and p.startswith("/"):
            keys.add(_path_key(p))
    return keys


def _existing_case_names():
    """已有用例名 -> 所在文件名。"""
    return {str(c["case"]).strip(): name
            for name, c in _iter_yaml_cases() if c.get("case")}


def normalize(obj):
    """对"结构字段"做安全规整（method 大写、path 去空白），返回改动说明列表。

    只动 method / path：协议层写法，不可能是"故意带空格"。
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
        elif _path_key(path) not in _known_path_keys():
            # 防"瞎编接口"：只允许 data/*.yaml 里出现过的接口（如 /reed 这种编出来的一律拒）
            problems.append(
                f"request.path 不在已知接口清单里: {path!r}（只允许 data/*.yaml 已有接口）"
            )

    status = obj.get("expect_status")
    if isinstance(status, bool) or not isinstance(status, int):
        problems.append(f"expect_status 必须是整数，实际 {status!r}")

    # ④ expect 不能空（没有断言等于没测），运算符必须在白名单里
    expect = obj.get("expect")
    if not isinstance(expect, dict) or not expect:
        problems.append("expect 必须是非空对象（没有断言等于没测）")
    else:
        for expr, want in expect.items():
            if not isinstance(expr, str) or not (expr.startswith("$") or expr.startswith("@")):
                problems.append(f"expect 的 key 不是合法断言表达式（$ 或 @ 开头）: {expr!r}")
                continue
            # 整份响应断言（@ 开头）：它的值是标量，不是 {op: want}，单独检查类型
            if expr.startswith("@"):
                if expr == "@length":
                    if isinstance(want, bool) or not isinstance(want, int):
                        problems.append(f"expect[{expr!r}] 的值必须是整数，实际 {want!r}")
                elif expr == "@not_empty":
                    if not isinstance(want, bool):
                        problems.append(f"expect[{expr!r}] 的值必须是 true/false，实际 {want!r}")
                else:
                    problems.append(f"不支持的整份断言 {expr!r}（只支持 @length / @not_empty）")
                continue
            if isinstance(want, dict):
                if not want:
                    problems.append(f"expect[{expr!r}] 是空对象")
                for op in want:
                    if op not in ALLOWED_OPS:
                        problems.append(f"expect[{expr!r}] 用了不支持的运算符 {op!r}")

    # ⑤ 查重：case 名不能和 data/*.yaml 里已有的重复
    case_name = obj.get("case")
    if isinstance(case_name, str) and case_name.strip():
        dup_file = _existing_case_names().get(case_name.strip())
        if dup_file:
            problems.append(
                f"用例重名：{case_name!r} 已存在于 data/{dup_file}，请换一个不重复的用例名或换场景"
            )

    return problems


def generate_case(rules, scene):
    """调模型生成一条用例草稿 → 规范化 → 校验（不合格自动回喂问题重试，最多 3 次请求），返回：
        {"ok": bool, "raw": str|None, "case": dict|None, "fixes": [...], "problems": [...], "attempts": int}
    任何失败都写进 problems，绝不抛异常。
    """
    result = {"ok": False, "raw": None, "case": None, "fixes": [],
              "problems": [], "attempts": 0}

    # ① 入口守卫：规则为空、或没写"方法 + path"就拒 —— 别让模型只能瞎编（也不白花一次 API 调用）
    rules_text = (rules or "").strip()
    if not rules_text:
        result["problems"].append("接口规则不能为空：至少写清接口方法和 path（如 POST /products）")
        return result
    if not re.search(r"\b(GET|POST|PUT|DELETE|PATCH)\b", rules_text, re.IGNORECASE) or "/" not in rules_text:
        result["problems"].append("接口规则里必须包含接口方法和 path（如 POST /products），否则模型只能瞎编")
        return result

    # ② 配置
    key = (_get_setting("LLM_API_KEY") or "").strip()
    if not key:
        result["problems"].append("找不到 LLM_API_KEY：环境变量和用户级环境变量里都没有")
        return result
    base_url = (_get_setting("LLM_BASE_URL") or "https://api.deepseek.com").rstrip("/")
    model = _get_setting("LLM_MODEL") or "deepseek-chat"

    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": build_prompt(rules, scene)},
    ]
    problems = []

    # 最多请求 3 次：第 1 次正常生成，失败后把校验问题回给模型让它改（最多重试 2 次）
    for attempt in range(1, 4):
        result["attempts"] = attempt
        payload = {
            "model": model,
            "messages": messages,
            "response_format": {"type": "json_object"},
            "temperature": 0,
        }

        # ③ 发请求：配置 / 网络 / 非 200 / 响应结构怪 —— 重试也没用，直接返回
        try:
            resp = requests.post(
                f"{base_url}/chat/completions",
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json=payload,
                timeout=60,
            )
        except requests.RequestException as e:
            result["problems"].append(f"调用模型失败: {type(e).__name__}: {e}")
            return result
        if resp.status_code != 200:
            result["problems"].append(f"模型返回 HTTP {resp.status_code}: {resp.text[:200]}")
            return result
        try:
            raw = resp.json()["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as e:
            result["problems"].append(f"模型响应结构异常: {type(e).__name__}: {e}")
            return result
        result["raw"] = raw

        # ④ 第一关：语法
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError as e:
            problems = [f"不是合法 JSON: {e}"]
            obj = None
        else:
            # ⑤ 规范化（只修 method/path）→ ⑥ 第二关：结构 / @ 值类型 / path 白名单 / 查重
            result["fixes"] = normalize(obj)
            problems = validate_case(obj)

        if not problems:
            result["ok"] = True
            result["case"] = obj
            result["problems"] = []
            result["yaml"] = yaml.safe_dump([obj], allow_unicode=True, sort_keys=False)  # 给前端的 YAML 片段
            return result

        # ⑦ 没通过：把上一轮回答 + 问题清单回给模型，下一轮按提示改
        messages.append({"role": "assistant", "content": raw})
        messages.append({
            "role": "user",
            "content": (
                "上一次输出没通过校验：\n- " + "\n- ".join(problems) +
                "\n请只输出修正后的 JSON 对象，不要解释。"
            ),
        })

    # 3 次都没过 → 返回最后一次的问题
    result["problems"] = problems
    return result
