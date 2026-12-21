r"""失败归因：pytest 失败输出 + 对应 case + 相关代码 → 让模型输出 JSON 诊断。

用法：
    .\.venv\Scripts\python.exe 练习\llm_diag.py                         # 默认 fail_A.txt，标准答案 用例问题
    .\.venv\Scripts\python.exe 练习\llm_diag.py 练习\fail_B.txt 接口缺陷  # 指定失败文件 + 标准答案

流程：读失败输出 → 抽取 FAILURES 段 → 找 case + mock 片段 → 调模型
      → json.loads → 校验字段/白名单 → 打印诊断 + 是否命中标准答案
"""
import json
import re
import sys
from pathlib import Path

import requests
import yaml

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:          # 从 练习/ 目录运行时，要能找到 common/ 和 data/
    sys.path.insert(0, str(ROOT))

from common.ai_case import _get_setting

CATEGORIES = {"用例问题", "接口缺陷", "环境问题", "未知"}
CASE_NAME = "商品名称字段类型为布尔值时被拒绝"     # 两个样本都盯着这条用例

SYSTEM_PROMPT = """你是接口自动化测试的失败归因助手。
只输出一个 JSON 对象，不要任何解释文字，不要 markdown 代码块（不要 ``` ）。
字段（都必须出现）：
- category: 只能是 "用例问题" / "接口缺陷" / "环境问题" / "未知" 之一
- suspect: 字符串，嫌疑位置（如 data/price_cases.yaml、mock/app.py:183，猜不出写 unknown）
- reason: 字符串，一两句根因，要引用证据（错误信息、状态码等）
- suggestion: 字符串，怎么修
判断依据：
- 期望值与实际值对不上、错误信息看起来合理 -> 多半是用例断言写错（用例问题）
- 状态码/返回体与接口规则不符、接口把非法数据收下了 -> 接口缺陷
- 连不上服务、超时、端口不通 -> 环境问题
"""


def extract_excerpt(text):
    """从 pytest 输出里抽出有用的部分：FAILURES / ERRORS 段 + 最后的 FAILED/ERROR 行，去掉 INFO 噪音。

    失败是断言/请求问题 → 段头是 FAILURES；服务没起连不上 → 段头是 ERRORS（fixture 报错）。
    段太长（如 26 条 ERROR 重复同一错误）就掐头去尾，别把上万行全喂给模型。
    """
    lines = text.splitlines()
    sec = re.compile(r"^=+ (FAILURES|ERRORS) =+$")
    start = next((i for i, l in enumerate(lines) if sec.match(l.strip())), None)
    if start is not None:
        end = next((i for i, l in enumerate(lines) if "short test summary" in l), len(lines))
        chunk = lines[start:end]
    else:
        chunk = lines[-40:]
    chunk = [l for l in chunk if not l.strip().startswith("INFO")]
    if len(chunk) > 80:
        chunk = chunk[:60] + ["...（中间省略）..."] + chunk[-15:]
    failed = next((l for l in reversed(lines) if l.startswith(("FAILED", "ERROR"))), "")
    if failed:
        chunk.append(failed)
    return "\n".join(chunk)


def build_user_prompt(fail_text, case, app_snippet):
    return (
        "【pytest 失败输出】\n" + fail_text + "\n\n"
        "【对应 case（data/price_cases.yaml）】\n" + yaml.safe_dump([case], allow_unicode=True, sort_keys=False) + "\n"
        "【接口相关代码（mock/app.py 片段，行号: 代码）】\n" + app_snippet + "\n"
    )


def validate_diag(obj):
    """校验模型诊断的 JSON，返回问题列表（空=合格）。"""
    problems = []
    if not isinstance(obj, dict):
        return [f"顶层不是 JSON 对象，而是 {type(obj).__name__}"]
    if obj.get("category") not in CATEGORIES:
        problems.append(f"category 非法: {obj.get('category')!r}（只能是 {sorted(CATEGORIES)}）")
    for key in ("suspect", "reason", "suggestion"):
        if not isinstance(obj.get(key), str) or not obj.get(key, "").strip():
            problems.append(f"{key} 必须是非空字符串，实际 {obj.get(key)!r}")
    return problems


def main():
    fail_file = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "练习" / "fail_A.txt"
    expected = sys.argv[2] if len(sys.argv) > 2 else "用例问题"   # 标准答案（样本 A）

    # 1) 失败输出（抽 FAILURES 段）
    excerpt = extract_excerpt(fail_file.read_text(encoding="utf-8"))

    # 2) 对应 case：在 price_cases.yaml 里按名字找
    cases = yaml.safe_load((ROOT / "data" / "price_cases.yaml").read_text(encoding="utf-8"))
    case = next(c for c in cases if c.get("case") == CASE_NAME)

    # 3) 接口相关代码片段：mock/app.py 里 name 校验那一行前后几行（带真实行号）
    app_lines = (ROOT / "mock" / "app.py").read_text(encoding="utf-8").splitlines()
    idx = next(i for i, l in enumerate(app_lines) if "name 必填且不能为空" in l)
    app_snippet = "\n".join(
        f"{i + 1}: {app_lines[i]}" for i in range(max(0, idx - 5), min(len(app_lines), idx + 2))
    )

    # 4) 发请求
    key = (_get_setting("LLM_API_KEY") or "").strip()
    if not key:
        sys.exit("找不到 LLM_API_KEY")
    base_url = (_get_setting("LLM_BASE_URL") or "https://api.deepseek.com").rstrip("/")
    model = _get_setting("LLM_MODEL") or "deepseek-chat"

    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": build_user_prompt(excerpt, case, app_snippet)},
        ],
        "response_format": {"type": "json_object"},
        "temperature": 0,
    }
    resp = requests.post(
        f"{base_url}/chat/completions",
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        json=payload, timeout=60,
    )
    print("HTTP", resp.status_code, "| 失败样本:", fail_file.name)
    if resp.status_code != 200:
        print("请求失败：", resp.text[:300])
        return

    raw = resp.json()["choices"][0]["message"]["content"]
    print("--- 模型原文 ---")
    print(raw)

    # 5) 解析 + 校验
    try:
        obj = json.loads(raw)
    except json.JSONDecodeError as e:
        print("不合格：不是合法 JSON ->", e)
        return
    problems = validate_diag(obj)
    if problems:
        print("诊断不合格：")
        for p in problems:
            print("  -", p)
        return

    # 6) 打印诊断 + 命中标准答案
    print("--- 诊断 ---")
    print("category  :", obj["category"])
    print("suspect   :", obj["suspect"])
    print("reason    :", obj["reason"])
    print("suggestion:", obj["suggestion"])
    print("标准答案  :", expected, "| 命中:", obj["category"] == expected)


if __name__ == "__main__":
    main()
