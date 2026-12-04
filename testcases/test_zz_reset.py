"""测试 /reset 接口：它能清空商品表。

为什么文件名带 zz：
    /reset 会整表清空，而 existing_product fixture 造的 2 条数据是 session 级的，
    要给 test_product 用。如果这个文件排在前面跑，fixture 的数据被清了，
    后面依赖它的用例全崩。
    pytest 按文件名排序执行，zz 排最后 —— 这是"测试之间互相干扰"时最简单的隔离办法。
    代价是依赖执行顺序，所以必须在这里写明，否则半年后没人知道为什么叫 zz。

为什么不写成 yaml：
    一条 yaml 用例只发一个请求，而这里要"造 → 查 → 清 → 再查"四个请求串起来，
    才证明得了"它真的清空了"。数据驱动适合单请求场景，多步流程还是 Python 直观。
"""
import pytest


def test_reset_能清空商品表(client, ctx):
    token = ctx.get("token")
    headers = {"Authorization": f"Bearer {token}"}

    # ① 自己造一条数据 —— 不依赖 existing_product，因为本测试马上就要把它们清掉
    created = client.post(
        "/products",
        json={"name": "reset-probe", "price": 1, "stock": 1,"category": "electronics"},
        headers=headers,
    )
    assert created.status_code == 201, (
        f"前置数据没造出来：{created.status_code} {created.text}"
    )
    pid = created.json()["id"]

    # ② 先确认它真的在库里 —— 少了这一步，"清空"证明不了任何事
    #    （如果它压根没写进去，清空后自然是空的，这条测试就成了摆设）
    found = client.get(f"/products/{pid}")
    assert found.status_code == 200, (
        f"刚创建的商品查不到：{found.status_code} {found.text}"
    )

    # ③ 清空
    reset = client.post("/reset")
    assert reset.status_code == 200, f"/reset 返回异常：{reset.status_code} {reset.text}"

    # ④ 确认整张表都空了
    listing = client.get("/products")
    assert listing.status_code == 200
    assert listing.json() == [], f"清空后仍有数据：{listing.json()}"
