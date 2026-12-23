"""平台自身的测试：用 FastAPI TestClient，不起服务器、不发真实请求。"""
import json

from fastapi.testclient import TestClient

from web.app import app

client = TestClient(app)


class FakeResp:
    """假的模型响应对象：只实现 ai_case.generate_case 用到的那两个属性/方法。"""

    status_code = 200
    text = ""

    def __init__(self, content):
        self._content = content

    def json(self):
        return {"choices": [{"message": {"content": self._content}}]}


def test_首页能列出用例():
    r = client.get("/")
    assert r.status_code == 200
    assert "price_cases.yaml" in r.text
    assert "test_sign.py" in r.text


def test_运行未知文件返回失败():
    r = client.post("/run?file=not_exist.yaml")
    body = r.json()
    assert body["ok"] is False
    assert "没找到" in body["output"]


def test_按文件运行能输出passed(monkeypatch):
    class Result:
        returncode = 0
        stdout = "7 passed in 0.01s"
        stderr = ""

    # 不真起子进程：全量跑时嵌套 pytest 的 teardown 会 POST /reset，清掉外层的数据
    monkeypatch.setattr("web.app.subprocess.run", lambda *a, **k: Result())

    r = client.post("/run?file=test_sign.py")
    body = r.json()
    assert body["ok"] is True
    assert "7 passed" in body["output"]


# ── AI 生成接口 /ai/gen-case 的单测（monkeypatch 掉模型调用，CI 不碰 DeepSeek）──

def test_AI生成_合格返回yaml(monkeypatch):
    content = json.dumps({
        "case": "平台单测AI临时用例XYZ",            # 不能和 data/*.yaml 重名，否则会触发查重
        "marks": ["mock"],
        "request": {"method": "POST", "path": "/products",
                    "json": {"name": "auto-x-${random_str(8)}", "price": 10,
                             "stock": 1, "category": "electronics"}},
        "expect_status": 400,
        "expect": {"$.error": {"contains": "price"}},
    }, ensure_ascii=False)
    monkeypatch.setattr("common.ai_case.requests.post", lambda *a, **k: FakeResp(content))

    r = client.post("/ai/gen-case", json={"rules": "POST /products price 必须是数字", "scene": "price 越界"})
    body = r.json()
    assert r.status_code == 200
    assert body["ok"] is True
    assert body["problems"] == []
    assert body["attempts"] == 1
    assert body["case"]["case"] == "平台单测AI临时用例XYZ"
    assert body["yaml"].startswith("- case:")


def test_AI生成_规则为空直接拒():
    r = client.post("/ai/gen-case", json={"rules": "", "scene": "x"})
    body = r.json()
    assert r.status_code == 200
    assert body["ok"] is False
    assert "接口规则不能为空" in body["problems"][0]
    assert body["attempts"] == 0


def test_AI生成_坏草稿重试3次后失败(monkeypatch):
    calls = []

    def fake_post(url, **kwargs):
        calls.append(kwargs["json"]["messages"])
        return FakeResp('{"case": "x"}')            # 缺一大堆字段，永远不合格

    monkeypatch.setattr("common.ai_case.requests.post", fake_post)
    r = client.post("/ai/gen-case", json={"rules": "POST /products price 必须是数字", "scene": "price 越界"})
    body = r.json()
    assert body["ok"] is False
    assert body["attempts"] == 3                    # 1 次生成 + 重试 2 次
    assert len(calls) == 3                          # 确实请求了 3 次
    assert body["problems"]                         # 最后一次的问题原因还在
    assert "没通过校验" in calls[1][-1]["content"]   # 第 2 次请求带回了上一轮的问题


# ── AI Agent 接口 /ai/agent 的单测（模型和 mock 请求都 monkeypatch，CI 不碰网络）──

class FakeMessageResp:
    """假的模型响应：返回整条 message（可能带 tool_calls）。"""
    status_code = 200
    text = ""

    def __init__(self, message):
        self._message = message

    def json(self):
        return {"choices": [{"message": self._message}]}


class FakeHttpResp:
    """假的对 mock 服务的 HTTP 响应。"""

    def __init__(self, status_code, body):
        self.status_code = status_code
        self._body = body
        self.text = json.dumps(body, ensure_ascii=False)

    def json(self):
        return self._body


def test_Agent_单工具成功(monkeypatch):
    llm_calls = []
    replies = [
        {"role": "assistant", "content": "", "tool_calls": [{
            "index": 0, "id": "call_x", "type": "function",
            "function": {"name": "get_product", "arguments": "{\"id\": 1}"}}]},
        {"role": "assistant", "content": "id=1 的商品价格是 99.0 元，库存 5 件"},
    ]

    def fake_post(url, **kwargs):
        assert url.endswith("/chat/completions")
        llm_calls.append(kwargs["json"]["messages"])
        return FakeMessageResp(replies[len(llm_calls) - 1])

    def fake_get(url, **kwargs):
        assert url.endswith("/products/1")
        return FakeHttpResp(200, {"id": 1, "name": "agent-demo", "price": 99.0, "stock": 5})

    monkeypatch.setattr("common.agent.requests.post", fake_post)
    monkeypatch.setattr("common.agent.requests.get", fake_get)

    r = client.post("/ai/agent", json={"task": "查 id=1 的价格"})
    body = r.json()
    assert r.status_code == 200
    assert body["ok"] is True
    assert body["steps"] == 2                     # 1 次调工具 + 1 次收尾
    assert len(llm_calls) == 2
    assert body["trace"][0]["name"] == "get_product"
    assert body["trace"][0]["args"] == {"id": 1}
    assert body["trace"][0]["status"] == 200
    assert "99" in body["final"]
    # 第 2 次请求里已经带上 tool 结果（回填成功）
    assert any(m.get("role") == "tool" for m in llm_calls[1])


def test_Agent_空任务直接拒(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("空任务不该调模型")

    monkeypatch.setattr("common.agent.requests.post", boom)
    r = client.post("/ai/agent", json={"task": "   "})
    body = r.json()
    assert r.status_code == 200
    assert body["ok"] is False
    assert "任务不能为空" in body["problems"][0]
    assert body["trace"] == []
    assert body["steps"] == 0


def test_Agent_到最大步数仍未收敛(monkeypatch):
    def fake_post(url, **kwargs):
        return FakeMessageResp({
            "role": "assistant", "content": "",
            "tool_calls": [{"index": 0, "id": "call_x", "type": "function",
                            "function": {"name": "get_product", "arguments": "{\"id\": 1}"}}]})

    def fake_get(url, **kwargs):
        return FakeHttpResp(200, {"id": 1, "name": "agent-demo", "price": 99.0, "stock": 5})

    monkeypatch.setattr("common.agent.requests.post", fake_post)
    monkeypatch.setattr("common.agent.requests.get", fake_get)
    monkeypatch.setattr("common.agent.MAX_STEPS", 2)

    r = client.post("/ai/agent", json={"task": "一直查"})
    body = r.json()
    assert body["ok"] is False
    assert body["steps"] == 2
    assert len(body["trace"]) == 2
    assert any("最大步数" in p for p in body["problems"])
