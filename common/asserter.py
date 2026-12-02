"""统一断言工具：把"怎么断言"集中在一个地方。

为什么要单独拆一个模块？
    断言散落在各个用例里，格式五花八门，失败信息也各不相同，排查很累。
    集中之后：yaml 只写"期望什么"，断言方式和报错格式全项目统一。

yaml 里能写的三种写法：

    expect:
      $.email: john@mail.com        # ① 普通：取出来等于这个值
      $.price: {gt: 0}              # ② 高级：contains / not_empty / gt / lt / type / length / regex
      $.title: {type: str}          # ② 高级：断言类型（名字随便，值必须对）
      $.images: {length: 1}         # ② 高级：断言长度（列表元素个数 / 字符串字符数）
      $.title: {regex: "^auto-"}    # ② 高级：断言能匹配正则
      @length: 1                    # ③ 整体：对整份响应做断言（@ 开头）

    高级断言可以叠加，写在一个 {} 里：
        $.title: {not_empty: true, type: str}    # 既要不为空，又要是字符串

⚠️ 为什么整体断言要用 `@length` 而不是 jsonpath 的 `$`？
    这个 jsonpath 库对单独一个 `$` 返回 False（实测），根本取不到东西，
    所以长度为 0 —— 用 `@` 前缀明确区分"这不是 jsonpath 表达式"。
"""
import builtins
import re
import json
from jsonschema import validate
from common.json_util import json_get
from common.logger import logger
from common.db import query_one
from config.settings import settings,BASE_DIR
from jsonschema.exceptions import ValidationError





def assert_status(resp, expected):
    """断言状态码。

    expected 可以是：
        201                 必须是 201
        [400, 404]          400 或 404 都算过（同一个错误不同站返回的不一样）
    """
    if isinstance(expected, list):
        assert resp.status_code in expected, (
            f"状态码期望 {expected} 之一，实际 {resp.status_code}，响应: {resp.text}"
        )
    else:
        assert resp.status_code == expected, (
            f"状态码期望 {expected}，实际 {resp.status_code}，响应: {resp.text}"
        )
    logger.info("状态码断言通过: %s", resp.status_code)


def assert_expect(data, expects, ctx):
    """按 yaml 的 expect 逐条断言。"""
    for expr, expected in (expects or {}).items():
        expected = ctx.render(expected)          # 期望值也支持 ${...}

        if expr.startswith("@"):
            _assert_whole(data, expr, expected)
        else:
            actual = json_get(data, expr)
            _assert_field(expr, actual, expected, data)

def assert_db(conf, ctx):
    """按 yaml 的 db_assert 做数据库断言。

    yaml 写法：
      db_assert:
        sql: SELECT name, price FROM products WHERE id = ${product_id}
        expect: [小米15, 4999]      # 按 SELECT 的列顺序比对
        # expect: null              # 写 null 表示"期望这一行查不到"
    """
    # ① 没写 db_assert 的用例直接跳过（runner 那边是无条件调用的）
    if not conf:
        return

    # ② 没配 db_path 的环境跳过 —— 不能因为加了新功能就把 dev/test 环境搞崩
    if settings.db_path is None:
        logger.warning("环境 [%s] 没配 db_path，跳过数据库断言", settings.env)
        return

    sql = ctx.render(conf["sql"])  # ③ 把 ${product_id} 换成真实 id
    expected = ctx.render(conf.get("expect"))  # ④ 期望值也支持 ${...}；None 原样返回

    row = query_one(sql)  # ⑤ 绕过接口代码，直接翻开数据库看

    if expected is None:  # ⑥-A 期望"查不到"
        assert row is None, (
            f"期望数据库里查不到这条记录，实际查到了：{row}\nSQL: {sql}"
        )
        logger.info("数据库断言通过：确实查不到。SQL: %s", sql)
        return

    # ⑥-B 期望"查得到"
    assert row is not None, (  # 先确认查得到，否则下面比对会报难懂的错
        f"期望数据库里查得到记录，实际一条都没查到\nSQL: {sql}"
    )
    assert list(row) == list(expected), (
        f"数据库记录不符\n期望: {list(expected)}\n实际: {list(row)}\nSQL: {sql}"
    )
    logger.info("数据库断言通过: %s", list(row))

def assert_schema(data, schema_name):
    """按 yaml 的 schema 字段做结构校验。"""
    # ① 没写 schema 的用例直接跳过（跟 assert_db 第一道门同一个套路）
    if not schema_name:
        return

    # ② 名字 → 文件路径：yaml 里写 product，就去找 schemas/product.json
    path = BASE_DIR / "schemas" / f"{schema_name}.json"
    assert path.exists(), f"schema 文件不存在: {path}"

    schema = json.loads(path.read_text(encoding="utf-8"))

    # ③ 校验，并把报错写成"能定位"的样子
    try:
        validate(data, schema)
    except ValidationError as e:
        raise AssertionError(f"响应结构不符合 {schema_name} 契约：字段 {e.json_path} {e.message}") from e

    logger.info("schema 断言通过: %s", schema_name)


def _assert_whole(data, expr, expected):
    """对整份响应做断言。"""
    if expr == "@length":
        assert len(data) == expected, (
            f"响应条数期望 {expected}，实际 {len(data)}，响应: {data}"
        )
    elif expr == "@not_empty":
        assert bool(data) is expected, (
            f"响应非空期望 {expected}，实际 {bool(data)}，响应: {data}"
        )
    else:
        raise ValueError(f"不支持的整体断言 {expr}。目前支持：@length / @not_empty")
    logger.info("整体断言通过: %s = %s", expr, expected)


def _assert_field(expr, actual, expected, data):
    """对某个字段做断言。expected 是字典就走高级断言，否则就是相等。"""
    if isinstance(expected, dict):
        for op, want in expected.items():
            _assert_advanced(expr, actual, op, want, data)
    else:
        assert actual == expected, (
            f"字段 {expr} 期望 {expected}，实际 {actual}，完整响应: {data}"
        )
        logger.info("字段断言通过: %s = %s", expr, expected)


def _assert_advanced(expr, actual, op, want, data):
    if op == "contains":
        # jsonpath 取出来的可能是列表，逐个检查
        targets = actual if isinstance(actual, list) else [actual]
        assert targets, f"字段 {expr} 取到空值，没法做包含断言，响应: {data}"
        for item in targets:
            assert want in str(item), (
                f"字段 {expr} 的值「{item}」不包含「{want}」，响应: {data}"
            )
    elif op == "not_empty":
        assert bool(actual), f"字段 {expr} 不应为空，实际 {actual}，响应: {data}"
    elif op in ("gt", "lt"):
        # 跟 contains / regex 同一个套路：jsonpath 写 $[*].xxx 取出来是列表，
        # 必须逐个比。直接 assert actual > want 会抛 TypeError（list 和 int 不能比）。
        #
        # 为什么这是框架的 bug 而不是用例写错：
        #   同一个文件里 contains 和 regex 都处理了列表，只有 gt/lt 漏了 ——
        #   内部不一致就是 bug。"所有元素都大于 100" 是合法需求，框架该支持。
        targets = actual if isinstance(actual, list) else [actual]
        assert targets, f"字段 {expr} 取到空值，没法比较大小，响应: {data}"
        for item in targets:
            if op == "gt":
                assert item > want, f"字段 {expr} 的值 {item} 应大于 {want}，响应: {data}"
            else:
                assert item < want, f"字段 {expr} 的值 {item} 应小于 {want}，响应: {data}"
    elif op == "type":
        # want 是 yaml 里写的字符串（"str" / "int" / "list"...），不是类型本身。
        # 跟 yaml_util 的 getattr(pytest.mark, m) 同一个套路：名字是数据给的，只能按名去找。
        want_type = getattr(builtins, want, None)
        assert isinstance(want_type, type), (
            f"字段 {expr} 的 type 断言写了不支持的类型名「{want}」，"
            f"可用：str / int / float / list / dict / bool / NoneType"
        )
        # ⚠️ 已知局限：bool 是 int 的子类，isinstance(True, int) 也是 True，
        #    所以 {type: int} 碰到布尔值会误判通过。要严谨得先把 bool 单独拦掉。
        assert isinstance(actual, want_type), (
            f"字段 {expr} 期望类型 {want}，实际类型 {type(actual).__name__}，值: {actual!r}"
        )
    elif op == "length":
        # 列表断言元素个数，字符串断言字符数；数字/None 没有长度，先拦掉再 len()
        assert hasattr(actual, "__len__"), (
            f"字段 {expr} 的值是 {type(actual).__name__}，它没有长度，"
            f"没法做 length 断言，值: {actual!r}"
        )
        assert len(actual) == want, (
            f"字段 {expr} 长度期望 {want}，实际 {len(actual)}，值: {actual!r}"
        )
    elif op == "regex":
        # 跟 contains 一样：jsonpath 取出来的可能是列表，逐个检查
        targets = actual if isinstance(actual, list) else [actual]
        assert targets, f"字段 {expr} 取到空值，没法做正则断言，响应: {data}"
        for item in targets:
            assert re.search(want, str(item)), (
                f"字段 {expr} 的值 {item!r} 不匹配正则「{want}」，响应: {data}"
            )
    else:
        raise ValueError(
            f"不支持的断言方式 {op}。"
            f"目前支持：contains / not_empty / gt / lt / type / length / regex"
        )
    logger.info("高级断言通过: %s %s %s", expr, op, want)
