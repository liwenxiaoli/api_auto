"""极简测试平台：列出用例 → 点运行 → 看结果。"""
import subprocess
import sys

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from common.yaml_util import load_yaml
from config.settings import BASE_DIR, DATA_DIR

app = FastAPI(title="接口自动化平台")
templates = Jinja2Templates(directory=str(BASE_DIR / "web" / "templates"))


def list_cases():
    groups = []
    # ① yaml 驱动的用例
    for f in sorted(DATA_DIR.glob("*.yaml")):
        cases = load_yaml(f.name) or []
        groups.append({
            "file": f.name,
            "count": len(cases),
            "cases": [c.get("case", "") for c in cases],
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
        text = py.read_text(encoding="utf-8")
        for name in names:
            if name in text:
                mapping[name] = py.relative_to(BASE_DIR).as_posix()
    # 手写的（不经过 yaml 的那 3 个文件）
    mapping["test_my_first.py"] = "testcases/test_my_first.py"
    mapping["test_sign.py"] = "testcases/test_sign.py"
    mapping["test_zz_reset.py"] = "testcases/test_zz_reset.py"
    return mapping


@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    return templates.TemplateResponse(request, "index.html", {"groups": list_cases()})


@app.post("/run")
def run(file: str):
    tc = yaml_to_testcase().get(file)
    if not tc:
        return {"ok": False, "output": f"没找到 {file} 对应的测试文件"}

    result = subprocess.run(
        [sys.executable, "-m", "pytest", tc, "--env=mock", "-q", "--tb=no"],
        cwd=str(BASE_DIR), capture_output=True, text=True, timeout=120,
    )
    return {
        "ok": result.returncode == 0,
        "output": (result.stdout + result.stderr).strip(),
    }
