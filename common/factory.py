def create_product(client, ctx, token, *, name=None, price=99, stock=10, category="electronics"):
    """造一条商品：发请求 + 登记清理 + 返回响应。"""
    resp = client.post(
        "/products",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "name": name or f"auto-fixture-${{random_str(6)}}",
            "price": price,
            "stock": stock,
            "category": category,
        },
    )
    assert resp.status_code == 201, f"前置数据没造出来：{resp.status_code} {resp.text}"
    item = resp.json()

    ctx.add_cleanup({
        "method": "DELETE",
        "path": f"/products/{item['id']}",
        "headers": {"Authorization": f"Bearer {token}"},
    })
    return item
