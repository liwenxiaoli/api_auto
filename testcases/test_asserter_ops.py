"""框架自测：asserter 里从没被用例用过的四个高级断言 + 兜底分支。

覆盖率报告里 common/asserter.py 缺 178-210，就是 lt / type / length / regex
四个运算符和"不支持的运算符"兜底。项目里一条 yaml 都没写过它们 ——
写了的代码从没跑过，跟没写一样，里面有没有 bug 谁也不知道。

这里不经过 HTTP，直接调 assert_expect（data 用普通 dict 代替响应）：
不依赖 mock 数据，也不用起服务，专门验证"断言本身写得对不对"。
每条都测两面：合法的要放过，不合法的要报错 —— 只测通过 = 假绿。
"""
from types import SimpleNamespace

import pytest

from common.asserter import assert_expect, assert_schema, assert_status

DATA = {
    "sku": "ABC-001",
    "price": 50,
    "tags": ["a", "b"],
    "scores": [10, 20],
}


@pytest.mark.parametrize("expr,expect", [
    ("$.price", {"lt": 100}),                      # 标量小于
    ("$.scores[*]", {"lt": 100}),                  # 列表里每个都小于
    ("$.sku", {"type": "str"}),                    # 类型对
    ("$.price", {"type": "int"}),
    ("$.tags", {"length": 2}),                     # 列表长度
    ("$.sku", {"length": 7}),                      # 字符串长度
    ("$.sku", {"regex": r"^ABC-\d+$"}),            # 单个值匹配正则
    ("$.tags[*]", {"regex": "^[ab]$"}),            # 列表逐个匹配正则
    ("$.sku", {"type": "str", "regex": "^ABC-"}),  # 叠加：一个 {} 里写多个运算符
], ids=["lt标量", "lt列表", "type_str", "type_int", "length列表", "length字符串", "regex单个", "regex列表", "叠加"])
def test_高级断言_该通过的放行(ctx, expr, expect):
    assert_expect(DATA, {expr: expect}, ctx)


@pytest.mark.parametrize("expr,expect,msg", [
    ("$.price", {"lt": 10}, "应小于"),
    ("$.scores[*]", {"lt": 15}, "应小于"),          # 10 过了，20 不过
    ("$.price", {"type": "str"}, "期望类型 str"),
    ("$.price", {"type": "number"}, "不支持的类型名"),  # 类型名写错
    ("$.price", {"length": 2}, "没有长度"),          # 数字没有长度
    ("$.tags", {"length": 3}, "长度期望 3"),
    ("$.sku", {"regex": "^XYZ"}, "不匹配正则"),
    ("$.sku", {"between": 1}, "不支持的断言方式"),   # 运算符不认识
], ids=["lt标量不过", "lt列表有一个不过", "type不过", "type名写错", "length数字", "length长度不过", "regex不过", "运算符不认识"])
def test_高级断言_该拒绝的报红(ctx, expr, expect, msg):
    with pytest.raises((AssertionError, ValueError), match=msg):
        assert_expect(DATA, {expr: expect}, ctx)


# ---- 守卫的失败路径：证明"检查本身真的会拦" ----

def test_状态码_写成列表_任一命中就放行():
    # 同一个错误，不同站点可能返回 400 也可能 404，所以允许写成列表
    resp = SimpleNamespace(status_code=404, text="{}")
    assert_status(resp, [400, 404])      # 404 在列表里 → 放行


def test_状态码_写成列表_一个都不命中_报红():
    resp = SimpleNamespace(status_code=500, text="boom")
    with pytest.raises(AssertionError, match=r"状态码期望 \[400, 404\] 之一"):
        assert_status(resp, [400, 404])


def test_schema_对不上_要报错且能定位到字段():
    # product.json 要求 id 是 integer、且 id/name/price 必填。
    # schema 断言最怕的是"失效了还全绿"——这里专门证明它真的会拦。
    with pytest.raises(AssertionError) as exc_info:
        assert_schema({"id": "abc", "name": "x", "price": 1}, "product")
    msg = str(exc_info.value)
    assert "不符合 product 契约" in msg
    assert "$.id" in msg                  # 报错里要指出是哪个字段不对

    with pytest.raises(AssertionError) as exc_info:
        assert_schema({"name": "x", "price": 1}, "product")   # 缺 id
    assert "不符合 product 契约" in str(exc_info.value)
