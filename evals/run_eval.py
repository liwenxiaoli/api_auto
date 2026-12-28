r"""AI Agent 评测脚本（AI 第 3 段 · 第 1-3 课：结构/行为层 + 内容层 + 稳定/性能）。

跑法（先在另一个窗口起 mock）：
    .\.venv\Scripts\python.exe mock\app.py
    .\.venv\Scripts\python.exe evals\run_eval.py
    .\.venv\Scripts\python.exe evals\run_eval.py --only multi_create_cheaper
    .\.venv\Scripts\python.exe evals\run_eval.py --threshold 0.9
    .\.venv\Scripts\python.exe evals\run_eval.py --repeat 3            # 稳定性：每条重复 3 次
    .\.venv\Scripts\python.exe evals\run_eval.py --repeat 2 --max-flaky 0.2 --max-p95 10

判分：
- 行为层（确定性）：工具名 must_call/must_not_call、状态码 allow_status、参数 arg_equals、副作用 after
- 内容层（粗）：final_any 关键词
- 内容层（要点）：points（正则，任一命中算该点命中）+ min_point_rate
- 内容层（judge）：case 带 judge 字段时调 evals/judge.py 的裁判模型打分，score >= pass_score 才算过

稳定/性能（--repeat N）：
- 单条 k/N 一致率；0<k<N 标 FLAKY；汇总 flaky 比例（--max-flaky 上限）
- 全量 p50/p95/max 耗时（--max-p95 上限）、token 消耗（prompt/completion/total）、llm_calls

注意：会真实调用大模型；每条 trial 开始前会 POST /reset 清空 mock 数据。
"""
import argparse
import json
import re
import sys
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path

import requests
import yaml

ROOT = Path(__file__).resolve().parent.parent
EVAL_DIR = Path(__file__).resolve().parent
for _p in (str(ROOT), str(EVAL_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from common.agent import MOCK_URL, run_agent
from judge import judge_answer

CASES_PATH = EVAL_DIR / "agent_cases.yaml"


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

    # ⑤-b 内容层（要点）：每个 point 的 patterns 里任一正则 search 命中 = 该点命中
    points = expect.get("points") or []
    if points:
        missed = []
        for pt in points:
            pats = pt.get("patterns") or []
            if not any(isinstance(p, str) and re.search(p, final) for p in pats):
                missed.append(pt.get("name") or str(pats))
        hit_rate = (len(points) - len(missed)) / len(points)
        need = expect.get("min_point_rate", 1.0)
        if hit_rate < need:
            fails.append(f"要点命中率 {hit_rate:.0%} 低于要求 {need:.0%}；未命中: {missed}")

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


def percentile(values, q):
    """近似百分位：排序后取 min(len-1, int(len*q)) 位置的值（q=0.5 → p50，q=0.95 → p95）。"""
    if not values:
        return 0.0
    vals = sorted(values)
    idx = min(len(vals) - 1, int(len(vals) * q))
    return vals[idx]


def _add_usage(total, usage):
    """把一次结果的 usage 累加进 total（缺字段按 0）。"""
    if not isinstance(usage, dict):
        return
    for k in ("prompt_tokens", "completion_tokens", "total_tokens", "llm_calls"):
        v = usage.get(k)
        if isinstance(v, int) and not isinstance(v, bool):
            total[k] += v


def write_report(report_path, data):
    """把评测汇总写成 markdown 报告 + 同名 .json（.md -> .json）。"""
    path = Path(report_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    json_path = path.with_suffix(".json")
    d = data

    md = [
        "# AI Agent 评测报告",
        "",
        f"- 生成时间: {d['time']}",
        f"- 评测集: `{d['cases_file']}`（{d['total']} 条） | 每条重复: {d['repeat']} 次 | mock: {d['mock_url']}",
        f"- 门槛: 通过率 >= {d['threshold']:.0%}，flaky 比例 <= {d['max_flaky']:.0%}，"
        f"p95 <= {d['max_p95'] if d['max_p95'] is not None else '不限'}",
    ]
    if d["gate_failures"]:
        md.append(f"- 结论: **FAIL**（{'; '.join(d['gate_failures'])}）")
    else:
        md.append("- 结论: **PASS**（所有门槛通过）")

    md += [
        "",
        "## 汇总",
        "",
        f"- 整体通过率: **{d['trials']['passed']}/{d['trials']['total']}**（{d['pass_rate']:.1%}）",
        f"- flaky 用例: {len(d['flaky'])}/{d['total']}（{d['flaky_rate']:.0%}）",
    ]
    for f in d["flaky"]:
        md.append(f"  - {f['id']}: {f['k']}/{f['n']}")
    md.append("- 按类别: " + "；".join(
        f"{c['category']} {c['passed']}/{c['total']}" for c in d["by_category"]))

    perf, tok = d["performance"], d["tokens"]
    md += [
        "",
        "## 性能与成本",
        "",
        f"- 耗时: p50={perf['p50']:.2f}s，p95={perf['p95']:.2f}s，max={perf['max']:.2f}s",
        f"- token: prompt={tok['prompt_tokens']}，completion={tok['completion_tokens']}，"
        f"total={tok['total_tokens']}，llm_calls={tok['llm_calls']}",
        "",
        "## 明细",
        "",
        "| id | 类别 | 结论 | k/N | avg | p95 | steps | 平均token | judge |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in d["rows"]:
        md.append(
            f"| {r['id']} | {r['category']} | {r['verdict']} | {r['k']}/{r['n']} | "
            f"{r['avg_s']:.2f}s | {r['p95_s']:.2f}s | {r['steps']} | {r['avg_tokens']} | "
            f"{r.get('judge') or '-'} |"
        )
    failed_rows = [r for r in d["rows"] if r["fails"]]
    if failed_rows:
        md += ["", "## 失败原因（去重）", ""]
        for r in failed_rows:
            md.append(f"### {r['id']}（{r['k']}/{r['n']}）")
            md.extend(f"- {f}" for f in r["fails"])
            md.append("")

    path.write_text("\n".join(md) + "\n", encoding="utf-8")
    json_path.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
    return path, json_path


def main(argv=None):
    ap = argparse.ArgumentParser(description="AI Agent 评测（结构/行为层 + 内容层 + 稳定/性能）")
    ap.add_argument("--only", default="", help="只跑某个 id（逗号分隔可多个）")
    ap.add_argument("--threshold", type=float, default=0.8, help="通过率门槛，低于它 exit 1")
    ap.add_argument("--repeat", type=int, default=1, help="每条样本重复跑几次（稳定性，默认 1）")
    ap.add_argument("--max-flaky", type=float, default=0.2, help="flaky 用例比例上限，超过 exit 1")
    ap.add_argument("--max-p95", type=float, default=None, help="全量 p95 耗时上限（秒），超过 exit 1；默认不限")
    ap.add_argument("--cases", default=str(CASES_PATH), help="评测集 yaml 路径")
    ap.add_argument("--report", default="", help="写评测报告到该路径(.md)，同时写同名 .json；默认不写")
    args = ap.parse_args(argv)
    args.repeat = max(1, args.repeat)

    cases = load_cases(args.cases)
    if args.only:
        wanted = {x.strip() for x in args.only.split(",") if x.strip()}
        cases = [c for c in cases if c.get("id") in wanted]
        if not cases:
            print(f"没有匹配 --only {args.only!r} 的样本")
            return 2

    print(f"评测集: {len(cases)} 条 | 重复: {args.repeat} 次/条 | mock: {MOCK_URL} | 门槛: {args.threshold:.0%}")
    print("-" * 110)
    rows = []
    all_times = []
    total_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "llm_calls": 0}
    passed_trials = 0
    total_trials = 0

    for case in cases:
        cid = case.get("id")
        judge_spec = case.get("judge") or {}
        recent = []                               # 该条每次 trial 的结果

        for _ in range(args.repeat):
            reset_and_seed(case.get("setup"))
            t0 = time.perf_counter()
            result = run_agent(case["task"])
            elapsed = time.perf_counter() - t0
            fails = check_case(case, result)
            trial_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "llm_calls": 0}
            _add_usage(trial_usage, result.get("usage"))
            judge_note = ""

            # ⑦ 内容层（judge）：样本带 judge 字段时，让裁判模型按 facts+rubric 打分
            if judge_spec:
                pass_score = judge_spec.get("pass_score", 4)
                js = judge_answer(
                    case.get("task", ""), result.get("final") or "",
                    judge_spec.get("facts", ""), judge_spec.get("rubric", ""),
                    pass_score=pass_score,
                )
                _add_usage(trial_usage, js.get("usage"))
                if js["problems"]:
                    fails.extend(f"judge: {p}" for p in js["problems"])
                    judge_note = "judge=ERR"
                else:
                    judge_note = f"judge={js['score']}/5"
                    if not js["passed"]:
                        fails.append(
                            f"judge 分数 {js['score']} 低于 pass_score {pass_score}：{js['reason']}"
                        )

            ok = not fails
            passed_trials += ok
            total_trials += 1
            all_times.append(elapsed)
            _add_usage(total_usage, trial_usage)
            recent.append({
                "ok": ok, "fails": fails, "elapsed": elapsed,
                "steps": result.get("steps", 0),
                "called": [t.get("name") for t in result.get("trace") or []],
                "usage": trial_usage, "judge_note": judge_note,
            })

        k = sum(1 for r in recent if r["ok"])
        n = len(recent)
        last = recent[-1]
        avg_t = sum(r["elapsed"] for r in recent) / n
        avg_tok = sum(r["usage"]["total_tokens"] for r in recent) // n
        verdict = "PASS" if k == n else ("FAIL" if k == 0 else "FLAKY")
        judge_note = ("  " + last["judge_note"]) if last["judge_note"] else ""
        print(f"{cid:<28} {verdict:<5} {k}/{n}  avg={avg_t:.1f}s  steps={last['steps']}  "
              f"tools={','.join(last['called']) or '-'}  tok={avg_tok}{judge_note}")
        seen = set()
        fails_unique = []
        for r in recent:
            for f in r["fails"]:
                if f not in seen:                 # N 次重复的同一失败原因只打一次
                    seen.add(f)
                    fails_unique.append(f)
                    print(f"    - {f}")
        rows.append({
            "id": cid, "category": case.get("category", "未分类"),
            "verdict": verdict, "k": k, "n": n,
            "avg_s": round(avg_t, 2), "p95_s": round(percentile([r["elapsed"] for r in recent], 0.95), 2),
            "steps": last["steps"], "tools": last["called"],
            "avg_tokens": avg_tok, "judge": last["judge_note"],
            "fails": fails_unique,
        })

    print("-" * 110)
    total = len(rows)
    rate = passed_trials / total_trials if total_trials else 0
    flaky = [r for r in rows if 0 < r["k"] < r["n"]]
    flaky_rate = len(flaky) / total if total else 0
    by_cat = defaultdict(lambda: [0, 0])
    for r in rows:
        by_cat[r["category"]][0] += r["k"]
        by_cat[r["category"]][1] += r["n"]

    p50 = percentile(all_times, 0.5)
    p95 = percentile(all_times, 0.95)
    print(f"汇总: {passed_trials}/{total_trials} trials passed, 整体通过率 {rate:.1%} | "
          f"flaky {len(flaky)}/{total} ({flaky_rate:.0%})")
    for r in flaky:
        print(f"  - flaky: {r['id']} {r['k']}/{r['n']}")
    for cat, (p, n) in by_cat.items():
        print(f"  - {cat}: {p}/{n}")
    print(f"性能: p50={p50:.2f}s  p95={p95:.2f}s  max={max(all_times) if all_times else 0:.2f}s | "
          f"tokens: prompt={total_usage['prompt_tokens']} completion={total_usage['completion_tokens']} "
          f"total={total_usage['total_tokens']} llm_calls={total_usage['llm_calls']}")

    gate_failures = []
    if rate < args.threshold:
        gate_failures.append(f"通过率 {rate:.1%} 低于门槛 {args.threshold:.0%}")
    if flaky_rate > args.max_flaky:
        gate_failures.append(f"flaky 比例 {flaky_rate:.0%} 超过上限 {args.max_flaky:.0%}")
    if args.max_p95 is not None and p95 > args.max_p95:
        gate_failures.append(f"p95 耗时 {p95:.2f}s 超过上限 {args.max_p95}s")

    failed = bool(gate_failures)
    for g in gate_failures:
        print(f"门槛未通过: {g} -> exit 1")

    if args.report:
        # 失败也写报告：失败原因和指标正是要看的东西
        report_data = {
            "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "cases_file": args.cases,
            "total": total,
            "repeat": args.repeat,
            "mock_url": MOCK_URL,
            "threshold": args.threshold,
            "max_flaky": args.max_flaky,
            "max_p95": args.max_p95,
            "passed": not failed,
            "gate_failures": gate_failures,
            "trials": {"passed": passed_trials, "total": total_trials},
            "pass_rate": rate,
            "flaky": [{"id": r["id"], "k": r["k"], "n": r["n"]} for r in flaky],
            "flaky_rate": flaky_rate,
            "by_category": [{"category": cat, "passed": p, "total": n}
                            for cat, (p, n) in by_cat.items()],
            "performance": {"p50": p50, "p95": p95, "max": max(all_times) if all_times else 0.0},
            "tokens": total_usage,
            "rows": rows,
        }
        try:
            md_path, json_path = write_report(args.report, report_data)
            print(f"报告已写入: {md_path} 和 {json_path}")
        except OSError as e:
            print(f"报告写入失败: {e}")

    if failed:
        return 1
    print("所有门槛通过 -> exit 0")
    return 0


if __name__ == "__main__":
    sys.exit(main())
