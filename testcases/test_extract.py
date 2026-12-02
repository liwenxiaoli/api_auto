"""第 6 周：通用 extract 机制（接口关联 + 占位符）。

注意看这个文件有多"薄"：
    没有 requests 调用、没有 jsonpath、没有一堆 assert ——
    全部交给 common/runner.py 和 data/extract_cases.yaml。

以后要加新场景：在 yaml 里再加一条，这个文件一行都不用改。
"""
import allure
import pytest

from common.runner import run_case
from common.yaml_util import load_cases

CASES = load_cases("extract_cases.yaml")

# 模块级标记：整份 yaml 都跑本地 mock（靶子已从公网迁过来，2026-12-02）
pytestmark = pytest.mark.mock


@allure.feature("extract 机制")
class TestExtract:

    @allure.story("登录取 token → 带 token 查资料 → 建商品取 id → 查询 → 删除清理")
    @pytest.mark.parametrize("case", CASES)
    def test_extract_demo(self, client, ctx, case, existing_product):
        run_case(client, case, ctx)
