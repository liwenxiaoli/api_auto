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
