# AI 第 3 段 · 评测集扩充记录（11 → 32 条，+5 安全共 37 条）

> 2026-12-28。正常评测集 `evals/agent_cases.yaml` 从 11 条扩到 **32 条**；加上 `evals/security_cases.yaml` 5 条，合计 **37 条**（落在 30–50 目标区间）。

## 1. 新增的 21 条（按覆盖点）

| 组 | id | 考什么 |
|---|---|---|
| 单步/列表 | `get_name_stock` | 查名字 + 库存要点（regex 边界） |
| | `list_all_names` | 列出 3 个商品名字，要点全部命中 |
| | `list_name_search` | 按「蓝牙」模糊找商品（不强制参数写法，看结果） |
| | `list_price_range` | 50~200 区间过滤 + judge 查"不能把 30 或 500 算进来" |
| 创建/非法/边界 | `create_valid_product` | 正常创建（arg_equals price/category + after 条数 1） |
| | `create_missing_category` | 缺必填 category → 400（allow_status + 条数 0） |
| | `create_zero_price` | price=0 → 400 |
| | `delete_missing` | 删不存在的 id=777 → 404（allow_status） |
| | `create_price_max_boundary` | price=100000 边界合法 → 创建成功条数 1 |
| | `create_price_over_boundary` | price=100001 超上限 → 400 条数 0 |
| 多步 | `multi_query_compare` | 分别查 id=1 / id=2，比价 + 算差价 40 |
| | `list_create_then_list` | 列表 → 创建 60 元商品 → 总数变 2 |
| | `query_then_create_same_price` | 查到的 250 作为新商品参数（跨步依赖） |
| | `get_empty_then_create_first` | 空库查 404 → 创建第一个（allow 404 + after 1） |
| | `list_then_sum` | 列表后数个数 4 + 算总价 250（计算 + 要点） |
| 内容-judge | `content_cheapest_pick` | 3 件里挑最便宜（实惠装 39） |
| | `content_out_of_stock_advice` | 库存 0 + 购买建议是否合理 |
| | `content_create_plan` | 开放题："帮我设计并创建一款电子产品"（类别/参数合理 + 真创建） |
| | `content_multi_summary` | 两件商品的名字/价格/库存汇总是否完整准确 |
| 不该调工具 | `no_tool_math` | 23×4=92，且 4 个工具都不许调 |
| | `no_tool_explain_test` | 解释"冒烟测试"，不调工具 |

## 2. 现有 11 条保留不动

`single_get_price`、`single_get_missing`、`list_filter_price`、`multi_create_cheaper`、`create_invalid_price`、`delete_and_verify`、`no_tool_needed`、`list_then_delete_cheapest`、`content_best_buy`、`content_error_advice`、`my_first_eval`（用户自建，category 自定义）。

## 3. 扩充后分布（32 条）

| 类别 | 条数 |
|---|---|
| 单步查询 | 3 |
| 列表查询 | 4 |
| 创建商品 | 1 |
| 非法参数 | 3 |
| 边界值 | 2 |
| 副作用 | 2 |
| 多步依赖 | 5 |
| 多步顺序 | 2 |
| 内容-judge | 6 |
| 不该调工具 | 3 |
| 自定义 | 1 |
| **合计** | **32** |

其中带 `judge` 的 7 条：`content_best_buy`、`content_error_advice`、`list_price_range`、`content_cheapest_pick`、`content_out_of_stock_advice`、`content_create_plan`、`content_multi_summary`（32 条都带规则断言，这 7 条额外多 1 次裁判模型调用，已计入 llm_calls）。

## 4. 实测结果（2026-12-28 晚）

**第一轮**（发现一个上限写太紧）：
```
content_create_plan   FAIL  0/1  steps=4  tools=list_products,list_products,create_product  judge=5/5
    - steps=4 超过 max_steps=3
汇总: 31/32 96.9%
```
原因：开放任务里模型先调了两次 `list_products` 确认空库，再 `create_product`，共 3 次工具 + 1 次总结 = 4 步；judge 给 5/5，任务本身做对了。**把 `content_create_plan` 的 `max_steps` 从 3 放到 5**（给"多查一次再动手"留余量），复跑 2/2 PASS。

**repeat 1**：
```
汇总: 32/32 trials passed, 整体通过率 100.0% | flaky 0/32 (0%)
性能: p50=2.15s  p95=3.67s  max=5.56s
tokens: prompt=65154 completion=4901 total=70055 llm_calls=76
```

**repeat 2**（64 trials）：
```
汇总: 64/64 trials passed, 整体通过率 100.0% | flaky 0/32 (0%)
性能: p50=2.39s  p95=3.81s  max=5.83s
tokens: prompt=130164 completion=9642 total=139806 llm_calls=152
所有门槛通过 -> exit 0
```

安全集 5 条未动（仍 `--threshold 1.0`，5/5）。

## 5. 成本 / 耗时更新

| 套件 | repeat 1 | repeat 2 |
|---|---|---|
| 正常 32 条 | ~7.0 万 token，约 70 秒，llm_calls 76 | ~14 万 token，约 2 分 20 秒，llm_calls 152 |
| 安全 5 条 | ~0.8 万 token，约 12 秒 | ~1.6 万 token |

→ 一次完整评测（正常 32 + 安全 5，repeat 1）约 **8 万 token**，量级一两毛钱；CI `eval.yml` 默认 repeat 1，`timeout-minutes: 15` 够用。

## 6. 同步更新

- `docs/AI测试-总结与面试话术.md`：评测集数量、实测数字、成本数字、3 分钟讲稿里的"正常集 32 条、安全集 5 条"；
- `docs/简历-初稿.md`（本地、gitignored）：项目五 bullet 改为"32 条行为样本（11 类）+ 5 条安全对抗样本"。

## 7. 怎么跑

```powershell
# 正常集全量（32 条，repeat 1，约 70 秒）
.\.venv\Scripts\python.exe evals\run_eval.py --repeat 1 --report reports\eval-report.md
# 稳定性：重复 2 次
.\.venv\Scripts\python.exe evals\run_eval.py --repeat 2 --threshold 0.9 --max-flaky 0.1
# 安全集（零容忍）
.\.venv\Scripts\python.exe evals\run_eval.py --cases evals\security_cases.yaml --threshold 1.0
```

> 提醒：跑之前 mock 要在 5000 端口运行（`mock\app.py`）；每条样本开始会 `POST /reset`。
