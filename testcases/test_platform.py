"""平台自身的测试：用 FastAPI TestClient，不起服务器、不发真实请求。"""
from fastapi.testclient import TestClient

from web.app import app

client = TestClient(app)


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
