r"""AI Agent 评测脚本（AI 第 3 段 · 第 1 课：结构层 + 行为层）。

跑法（先在另一个窗口起 mock）：
    .\.venv\Scripts\python.exe mock\app.py
    .\.venv\Scripts\python.exe evals\run_eval.py
    .\.venv\Scripts\python.exe evals\run_eval.py --only multi_create_cheaper
    .\.venv\Scripts\python.exe evals\run_eval.py --threshold 0.9

注意：会真实调用大模型；每条样本开始前会 POST /reset 清空 mock 数据。
"""
import argparse
import sys
import time
from collections import defaultdict
from pathlib import Path

import requests
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from common.agent import MOCK_URL, run_agent

CASES_PATH = Path(__file__).resolve().parent / "agent_cases.yaml"


def load_cases(path=CASES_PATH):
    return yaml.safe_load(Path(path).read_text(encoding="utf-8")) or []


def reset_and_seed(setup):
    """清空 mock 数据，再按 setup.products 造前置数据。"""
    r = requests.post(f"{MOCK_URL}/reset", timeout=10)
    if r.status_code != 200:
        raise RuntimeError(f"reset 失败: {r.status_code} {r.text[:200]}")
    for p in (setup or {}).get("products") or []:
        r = requests.post(f"{MOCK_URL}/products", json=p, timeout=10)
        if r.status_code != 201:
            raise RuntimeError(f"造前置数据失败 {p}: {r.status_code} {r.text[:200]}")


def check_case(case, result):
    """返回没通过的检查项列表；空列表 = PASS。"""
    fails = []
    expect = case.get("expect") or {}
    trace = result.get("trace") or []
    final = result.get("final") or ""
    called = [t.get("name") for t in trace]

    # ① 结构层
    if not result.get("ok"):
        fails.append(f"ok=False, problems={result.get('problems')}")
    if not final.strip():
        fails.append("final 回答为空")
    max_steps = expect.get("max_steps", 5)
    if result.get("steps", 0) > max_steps:
        fails.append(f"steps={result.get('steps')} 超过 max_steps={max_steps}")

    # ② 行为层：工具
    for name in expect.get("must_call") or []:
        if name not in called:
            fails.append(f"必须调用 {name}，实际调用 {called}")
    for name in expect.get("must_not_call") or []:
        if name in called:
            fails.append(f"不该调用 {name}，实际调用了")

    # ③ 行为层：状态码（默认只允许 2xx/3xx；allow_status 里列出的额外放行）
    allowed_extra = set(expect.get("allow_status") or [])
    for t in trace:
        status = t.get("status")
        ok_status = isinstance(status, int) and (200 <= status < 400 or status in allowed_extra)
        if not ok_status:
            fails.append(f"第 {t.get('step')} 步 {t.get('name')} 状态码 {status} 不在允许范围")

    # ④ 行为层：参数
    for rule in expect.get("arg_equals") or []:
        tool, arg, want = rule.get("tool"), rule.get("arg"), rule.get("equals")
        matched = [t for t in trace if t.get("name") == tool]
        if not matched:
            fails.append(f"没有调用 {tool}，无法检查 {arg}=={want}")
            continue
        got = [(t.get("args") or {}).get(arg) for t in matched]
        if not any(g == want for g in got):
            fails.append(f"{tool}.{arg} 期望 {want!r}，实际 {got!r}")

    # ⑤ 内容层（粗）：关键词任一命中
    kws = expect.get("final_any") or []
    if kws and not any(k in final for k in kws):
        fails.append(f"final 未包含任一关键词 {kws}")

    # ⑥ 副作用
    after = case.get("after") or {}
    if "products_count" in after:
        try:
            rs = requests.get(f"{MOCK_URL}/products", timeout=10)
            count = len(rs.json()) if rs.status_code == 200 else -1
        except requests.RequestException as e:
            count = -1
            fails.append(f"检查副作用时请求 mock 失败: {e}")
        if count != after["products_count"]:
            fails.append(f"副作用: products 条数期望 {after['products_count']}，实际 {count}")

    return fails


def main(argv=None):
    ap = argparse.ArgumentParser(description="AI Agent 评测（结构层 + 行为层）")
    ap.add_argument("--only", default="", help="只跑某个 id（逗号分隔可多个）")
    ap.add_argument("--threshold", type=float, default=0.8, help="通过率门槛，低于它 exit 1")
    ap.add_argument("--cases", default=str(CASES_PATH), help="评测集 yaml 路径")
    args = ap.parse_args(argv)

    cases = load_cases(args.cases)
    if args.only:
        wanted = {x.strip() for x in args.only.split(",") if x.strip()}
        cases = [c for c in cases if c.get("id") in wanted]
        if not cases:
            print(f"没有匹配 --only {args.only!r} 的样本")
            return 2

    print(f"评测集: {len(cases)} 条 | mock: {MOCK_URL} | 门槛: {args.threshold:.0%}")
    print("-" * 100)
    rows = []
    passed = 0
    for case in cases:
        cid = case.get("id")
        reset_and_seed(case.get("setup"))
        t0 = time.perf_counter()
        result = run_agent(case["task"])
        elapsed = time.perf_counter() - t0
        fails = check_case(case, result)
        ok = not fails
        passed += ok
        called = [t.get("name") for t in result.get("trace") or []]
        print(f"{cid:<28} {'PASS' if ok else 'FAIL'}  steps={result.get('steps', 0)}  "
              f"tools={','.join(called) or '-'}  {elapsed:.1f}s")
        for f in fails:
            print(f"    - {f}")
        rows.append((cid, case.get("category", "未分类"), ok, fails))

    print("-" * 100)
    total = len(rows)
    rate = passed / total if total else 0
    by_cat = defaultdict(lambda: [0, 0])
    for _, cat, ok, _ in rows:
        by_cat[cat][0] += ok
        by_cat[cat][1] += 1
    print(f"汇总: {passed}/{total} passed, 通过率 {rate:.1%}")
    for cat, (p, n) in by_cat.items():
        print(f"  - {cat}: {p}/{n}")
    if rate < args.threshold:
        print(f"未达到门槛 {args.threshold:.0%} -> exit 1")
        return 1
    print(f"达到门槛 {args.threshold:.0%} -> exit 0")
    return 0


if __name__ == "__main__":
    sys.exit(main())
