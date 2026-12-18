"""最早期手写的 4 条用例（2026-12-02 迁到本地 mock）。

保留它们的意义：这是"不用 yaml、直接写 requests 断言"的对照版本 ——
同样 4 个场景，yaml 驱动版只改数据，这一版要改代码。

迁到 mock 后有三处语义变化，都是刻意的：
  1. 字段 title → name（契约以 mock 为准）
  2. "price_min 单独传会被忽略"是公网的缺陷，mock 里它**真的生效** ——
     所以断言从"证明它有缺陷"改成"证明过滤正确"
  3. 假 token 现在会真的被拒（mock 比对 token 本身，不只看 Bearer 前缀）
"""
import pytest

# 模块级标记：本文件所有用例都归 mock 组，CI 跑 -m mock 才能选中
pytestmark = pytest.mark.mock


@pytest.fixture(autouse=True)
def _seed(existing_product):
    """4 条用例都依赖 fixture 造的 2 条商品（价格 99 / 150）。"""
    return existing_product


def test_查询商品列表(client):
    resp = client.get("/products", params={"limit": 2, "offset": 0})
    assert resp.status_code == 200
    data = resp.json()
    assert len(data) == 2          # 只依赖 fixture 造的 2 条，不靠前面用例残留
    assert data[0]["name"]


def test_价格都是正数(client):
    resp = client.get("/products", params={"limit": 5, "offset": 0})
    assert resp.status_code == 200, f"实际状态码 {resp.status_code}"

    data = resp.json()
    for item in data:
        assert item["price"] > 0, f'价格异常:{item["name"]}={item["price"]}'


def test_价格区间过滤(client):
    # mock 里 price_min 单独传就生效（公网那个站会忽略，是它的缺陷，不必复制）
    resp = client.get("/products", params={"price_min": 100, "limit": 5})
    assert resp.status_code == 200
    prices = [item["price"] for item in resp.json()]
    assert prices, "查到 0 条，断言没意义"
    for price in prices:
        assert price >= 100, f"price_min 没生效，返回了 {price}"

    # 上下限一起传：只保留 [50, 120] 之间的（fixture 的 99 留下、150 被排除）
    resp = client.get("/products", params={"price_min": 50, "price_max": 120, "limit": 5})
    assert resp.status_code == 200
    prices = [item["price"] for item in resp.json()]
    assert prices, "查到 0 条，断言没意义"
    for price in prices:
        assert 50 <= price <= 120, f"超出区间的价格: {price}"


def test_假token访问会被拒绝(client):
    client.set_header("Authorization", "Bearer token")
    resp = client.get("/auth/profile")
    assert resp.status_code == 401
    client.remove_header("Authorization")
