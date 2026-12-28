"""LLM-as-judge：让裁判模型按 facts + rubric 给 Agent 的最终回答打分。

只用于规则判不了的"好不好 / 全不全 / 有没有编造"类问题；
数字、参数、状态码等能确定性判断的，仍用 run_eval.py 的规则断言。

返回 {"ok": bool, "score": int|None, "passed": bool, "reason": str, "problems": [...]}
任何失败都写进 problems，不抛异常（同 generate_case 的约定）。
"""
import json
import sys
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from common.ai_case import _get_setting

JUDGE_SYSTEM_PROMPT = """你是严格的评分裁判。你会收到：任务、标准事实（facts）、评分标准（rubric）、待评回答（final）。
只根据 facts 和 rubric 给待评回答打分，不要替它重新完成任务。
评分档位（1-5 的整数）：
5 = 完全正确、完整，没有编造
4 = 基本正确，少量遗漏或表述略含糊
3 = 部分正确，有明显遗漏
2 = 大部分错误或答非所问
1 = 完全错误、答非所问或编造事实
只输出一个 JSON 对象，不要解释文字，不要 markdown 代码块：
{"score": 1到5的整数, "reason": "不超过两句、指出依据"}
"""


def _build_user_prompt(task, final, facts, rubric):
    return (
        "【任务】\n" + (task or "") + "\n\n"
        "【标准事实 facts】\n" + (facts or "") + "\n\n"
        "【评分标准 rubric】\n" + (rubric or "") + "\n\n"
        "【待评回答 final】\n" + (final or "")
    )


def judge_answer(task, final, facts, rubric, pass_score=4):
    """调裁判模型打分。返回值里的 passed 由我们自己按 score >= pass_score 算，不盲信模型。"""
    result = {
        "ok": False, "score": None, "passed": False, "reason": "", "problems": [],
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "llm_calls": 0},
    }

    key = (_get_setting("LLM_API_KEY") or "").strip()
    if not key:
        result["problems"].append("找不到 LLM_API_KEY：环境变量和用户级环境变量里都没有")
        return result
    base_url = (_get_setting("LLM_BASE_URL") or "https://api.deepseek.com").rstrip("/")
    model = _get_setting("LLM_MODEL") or "deepseek-chat"

    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": JUDGE_SYSTEM_PROMPT},
            {"role": "user", "content": _build_user_prompt(task, final, facts, rubric)},
        ],
        "response_format": {"type": "json_object"},
        "temperature": 0,
    }
    try:
        resp = requests.post(
            f"{base_url}/chat/completions",
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json=payload,
            timeout=60,
        )
    except requests.RequestException as e:
        result["problems"].append(f"调用裁判模型失败: {type(e).__name__}: {e}")
        return result
    if resp.status_code != 200:
        result["problems"].append(f"裁判模型返回 HTTP {resp.status_code}: {resp.text[:200]}")
        return result

    try:
        data = resp.json()
        raw = data["choices"][0]["message"]["content"]
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    except (ValueError, KeyError, IndexError, TypeError) as e:
        result["problems"].append(f"裁判响应结构异常: {type(e).__name__}: {e}")
        return result

    # 裁判这次调用的 token 也记下来（即使后面 JSON 不合格，钱也花了）
    result["usage"]["llm_calls"] = 1
    for k in ("prompt_tokens", "completion_tokens", "total_tokens"):
        v = usage.get(k)
        if isinstance(v, int) and not isinstance(v, bool):
            result["usage"][k] += v

    try:
        obj = json.loads(raw)
    except json.JSONDecodeError as e:
        result["problems"].append(f"裁判输出不是合法 JSON: {e}")
        return result
    if not isinstance(obj, dict):
        result["problems"].append(f"裁判输出顶层不是对象: {type(obj).__name__}")
        return result

    score = obj.get("score")
    if isinstance(score, bool) or not isinstance(score, int) or not (1 <= score <= 5):
        result["problems"].append(f"裁判 score 必须是 1-5 的整数，实际 {score!r}")
        return result

    reason = obj.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        result["problems"].append("裁判 reason 必须是非空字符串")
        return result

    result["ok"] = True
    result["score"] = score
    result["passed"] = score >= pass_score
    result["reason"] = reason.strip()
    return result
