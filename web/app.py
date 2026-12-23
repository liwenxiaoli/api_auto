"""极简测试平台：列出用例 → 点运行 → 看结果。"""
import re
import subprocess
import sys
from datetime import datetime
from threading import Lock

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from common.ai_case import generate_case
from common.agent import run_agent
from common.yaml_util import load_yaml
from config.settings import BASE_DIR, DATA_DIR

app = FastAPI(title="接口自动化平台")
templates = Jinja2Templates(directory=str(BASE_DIR / "web" / "templates"))

HISTORY = []                    # 最近运行记录（内存里，重启清空）
_history_lock = Lock()          # 保护 HISTORY 的写入
_run_lock = Lock()              # 同时只允许一个 pytest 进程跑（防共享 shop.db 冲突）
_collect_cache = {}             # 测试文件 → 收集树输出（缓存，避免单条运行重复 collect）
_collect_lock = Lock()          # 保护收集缓存


def _placeholders(obj):
    """递归收集 case 里出现的 ${变量名}（跳过 ${random_str(8)} 这种函数调用）。"""
    if isinstance(obj, str):
        names = set()
        for m in re.finditer(r"\$\{([^}]+)\}", obj):
            key = m.group(1).strip()
            if "(" not in key:
                names.add(key)
        return names
    if isinstance(obj, dict):
        out = set()
        for v in obj.values():
            out |= _placeholders(v)
        return out
    if isinstance(obj, list):
        out = set()
        for v in obj:
            out |= _placeholders(v)
        return out
    return set()


# conftest 固定注入的变量（init_context / existing_product），不算「依赖前序」
_CONFTEST_VARS = {"token", "email", "password",
                  "product_id", "product_name", "product_price", "product_id_2"}


def _annotate_cases(cases):
    """给用例列表加依赖标记：用了本文件前面用例 extract 写进变量池的变量 → depends=True。

    排除两类：conftest 固定注入的变量、本用例自己 extract 的变量（cleanup 里用）。
    """
    produced = set()
    result = []
    for c in cases:
        ext = c.get("extract") or {}
        own = set(ext.keys()) if isinstance(ext, dict) else set()
        used = _placeholders(c) - own - _CONFTEST_VARS
        result.append({"name": c.get("case", ""), "depends": bool(used & produced)})
        produced |= own
    return result


def list_cases():
    groups = []
    # ① yaml 驱动的用例
    for f in sorted(DATA_DIR.glob("*.yaml")):
        cases = load_yaml(f.name) or []
        groups.append({
            "file": f.name,
            "count": len(cases),
            "cases": _annotate_cases(cases),
        })
    # ② 手写的（没被任何 yaml 引用的 testcases 文件）
    mapped = {v for k, v in yaml_to_testcase().items() if k.endswith(".yaml")}
    for py in sorted((BASE_DIR / "testcases").glob("test_*.py")):
        rel = py.relative_to(BASE_DIR).as_posix()
        if rel in mapped:
            continue
        groups.append({
            "file": py.name,
            "count": py.read_text(encoding="utf-8").count("def test_"),
            "cases": [],
        })
    return groups


def yaml_to_testcase():
    mapping = {}
    names = {f.name for f in DATA_DIR.glob("*.yaml")}
    for py in sorted((BASE_DIR / "testcases").glob("test_*.py")):
        rel = py.relative_to(BASE_DIR).as_posix()
        text = py.read_text(encoding="utf-8")
        for name in names:
            if name in text:
                mapping[name] = rel
        # 手写的（没被 yaml 引用的，如 test_sign.py / test_platform.py）：文件名自己当 key
        mapping.setdefault(py.name, rel)
    return mapping


def list_marks():
    """数据里出现过的全部 marks，给页面「按标记运行」按钮用。"""
    marks = []
    for f in sorted(DATA_DIR.glob("*.yaml")):
        for c in load_yaml(f.name) or []:
            for m in c.get("marks", []) or []:
                if m not in marks:
                    marks.append(m)
    return marks


@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    return templates.TemplateResponse(
        request, "index.html",
        {"groups": list_cases(), "marks": list_marks()},
    )


def run_pytest(target, label=None):
    """跑 pytest 子进程，返回 {ok, output}，并记一条运行记录。

    target 可以是 str（文件路径 / nodeid）或 list（pytest 参数，如 ["-m", "smoke"]）。
    """
    args = target if isinstance(target, list) else [target]
    label = label or " ".join(args)
    try:
        # 运行锁：同一时刻只允许一个 pytest 进程碰 shop.db
        with _run_lock:
            result = subprocess.run(
                [sys.executable, "-m", "pytest", *args, "--env=mock",
                 "-q", "--tb=line", "-rf"],
                cwd=str(BASE_DIR), capture_output=True, text=True, timeout=120,
            )
        output = (result.stdout + result.stderr).strip()
        ok = result.returncode == 0
        summary = output.splitlines()[-1].strip("= ").strip() if output else ""
    except subprocess.TimeoutExpired as e:
        # 超时也要返回结果，不能让 FastAPI 抛 500
        output = f"运行超时（超过 120 秒）\n{e}"
        ok = False
        summary = "运行超时"
    with _history_lock:
        HISTORY.insert(0, {
            "time": datetime.now().strftime("%H:%M:%S"),
            "scope": label,
            "ok": ok,
            "summary": summary,
        })
        del HISTORY[10:]        # 只留最近 10 条
    return {"ok": ok, "output": output}


@app.post("/run")
def run(file: str):
    tc = yaml_to_testcase().get(file)
    if not tc:
        return {"ok": False, "output": f"没找到 {file} 对应的测试文件"}
    return run_pytest(tc)


@app.post("/run-all")
def run_all():
    return run_pytest("testcases")


def _collect_tree(tc):
    """拿 pytest 的收集树，结果缓存；yaml 改了自动失效。

    缓存键 = (测试文件, 对应 yaml 的 mtime)。不用文件名单独做键，是因为
    用例名写在 yaml 里——yaml 改了，收集树就变了，必须重新收集。
    """
    yaml_name = next((k for k, v in yaml_to_testcase().items()
                      if k.endswith(".yaml") and v == tc), None)
    yaml_path = DATA_DIR / yaml_name if yaml_name else None
    mtime = yaml_path.stat().st_mtime if yaml_path and yaml_path.exists() else 0
    key = (tc, mtime)
    with _collect_lock:
        if key not in _collect_cache:
            r = subprocess.run(
                [sys.executable, "-m", "pytest", tc, "--env=mock", "--collect-only"],
                cwd=str(BASE_DIR), capture_output=True, text=True, timeout=60,
            )
            _collect_cache[key] = r.stdout
        return _collect_cache[key]


def _nodeid_for_case(file, case_name):
    """拿单条用例的 nodeid。

    pytest 9 把中文参数 id 转义成 \\uXXXX（收集输出里也是转义串），
    直接传中文 nodeid 匹配不到 —— 得构造转义后的 id 去收集结果里找。
    """
    tc = yaml_to_testcase().get(file)
    if not tc:
        return None
    escaped = "".join(ch if ord(ch) < 128 else f"\\u{ord(ch):04x}" for ch in case_name)
    cls = None
    for line in _collect_tree(tc).splitlines():
        s = line.strip()
        if s.startswith("<Class "):
            cls = s[len("<Class "):-1]
        elif s.startswith("<Module "):
            cls = None
        elif s.startswith("<Function ") and escaped in s:
            func = s[len("<Function "):-1]
            return "::".join([tc] + ([cls] if cls else []) + [func])
    return None


@app.post("/run-case")
def run_case(file: str, case: str):
    nodeid = _nodeid_for_case(file, case)
    if not nodeid:
        return {"ok": False, "output": f"没找到用例：{case}"}
    return run_pytest(nodeid, label=f"{file}::{case}")


@app.post("/run-mark")
def run_mark(mark: str):
    return run_pytest(["-m", mark], label=f"标记 {mark}")


@app.get("/history")
def get_history():
    return HISTORY


# ── AI 用例生成（AI 第 1 段 · 第 3 课）──────────────────────────────────
class GenCaseReq(BaseModel):
    rules: str = ""
    scene: str = ""


@app.post("/ai/gen-case")
def ai_gen_case(req: GenCaseReq):
    """调大模型生成一条 JSON 用例草稿 → 本地两道关校验 → 返回 {ok, raw, case, fixes, problems}。

    用 def 不用 async def：调模型要几秒，FastAPI 会把同步函数丢进线程池，不阻塞其它请求。
    成功失败都返回 200，失败原因在 problems 里（不抛 500 给页面）。
    """
    return generate_case(req.rules, req.scene)


# ── AI Agent 多工具循环（AI 第 2 段 · 第 3 课）────────────────────────────
class AgentReq(BaseModel):
    task: str = ""


@app.post("/ai/agent")
def ai_agent(req: AgentReq):
    """给一句话任务，Agent 自己决定调哪些 mock 工具；返回 {ok, final, trace, problems, steps}。

    同 /ai/gen-case：同步 def（丢线程池）、失败返回 200 + ok:false（不抛 500）。
    """
    return run_agent(req.task)
