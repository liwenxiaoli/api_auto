"""price 字段的边界用例（数据驱动，跑在本地 mock 上）。

为什么单独一个文件：
    它跑的是 mock（--env=mock，marks=mock），跟 product_cases.yaml 的公网用例
    不是同一个靶子 —— 字段名（name/stock vs title/categoryId）、path（带不带斜杠）都不同。
    混在一个文件里，任何一边的环境切换都会把另一边拖红。

跑：
    python mock/app.py                        # 另开终端，别关
    pytest -m mock --env=mock -k price -q
"""
import pytest

from common.runner import run_case
from common.yaml_util import load_cases

CASES = load_cases("price_cases.yaml")


@pytest.mark.parametrize("case", CASES)
def test_price_boundary(client, ctx, case,existing_product):
    run_case(client, case, ctx)
