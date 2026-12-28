# AI 第 3 段 · 第 1 课：Agent 评测框架（结构层 + 行为层）

> 2026-12-23。第一次给 Agent 上"评测集 + 判分 + 通过率 + 门槛"。
> 文件：`evals/agent_cases.yaml`（8 条样本）、`evals/run_eval.py`（评测脚本）

## 1. 为什么不能直接写 assert

普通接口测试是"同输入 → 同输出"。Agent 每次可能选不同的工具顺序、措辞也不一样，但有几件事是确定的：

| 可确定断言（在 trace 里） | 不确定（在 final 文本里） |
|---|---|
| 该调的工具有没有调（`get_product`） | 具体怎么措辞 |
| 不该调的有没有乱调 | 数字写成 "99" 还是 "99.0 元" |
| 关键参数对不对（`price=89`） | 中间推理过程 |
| 状态码有没有把 4xx 当成功 | — |
| 步数是否失控 | — |
| 真实副作用（删了没、建了没） | — |

所以先做**结构层 + 行为层**（全部是对 `trace` 的确定性断言），内容层只做"关键词任一命中"的粗检查，后面第 2 课再上 LLM-as-judge。

## 2. 样本格式（`evals/agent_cases.yaml`）

```yaml
- id: single_get_price            # 唯一 id，--only 用
  category: 单步查询               # 分组统计用
  task: "查一下 id=1 的商品价格和库存，用中文简短回答。"
  setup:                          # 跑之前先 POST /reset，再按这里造数据
    products:
      - {name: "评测-标准", price: 99, stock: 5, category: "electronics"}
  expect:
    must_call: ["get_product"]    # 必须出现在 trace 的工具
    must_not_call: []             # 不允许出现的工具
    arg_equals:                   # 某工具某参数必须等于某值
      - {tool: "create_product", arg: "price", equals: 89}
    final_any: ["99"]             # final 至少含其中一个关键词
    allow_status: [400, 404]      # 允许的非 2xx（默认只允许 2xx/3xx）
    max_steps: 3                  # 步数上限（默认 5）
  after:                          # 跑完后的副作用检查（可选）
    products_count: 1
```

所有字段都可省略，省略即不检查该项。

## 3. 判分规则（`run_eval.py::check_case`，全过才 PASS）

1. **结构层**：`ok is True`、`final` 非空、`steps <= max_steps`
2. **工具**：`must_call` ⊆ trace 中出现的 name；`must_not_call` ∩ 出现的 name = ∅
3. **状态码**：每条 trace 的 `status` 是 2xx/3xx 或在 `allow_status` 里；否则（含 0、500）判失败——**不许把报错当成功**
4. **参数**：`arg_equals` 每条在对应工具的某次调用上成立（`89.0 == 89` 视为相等）
5. **内容（粗）**：`final` 包含 `final_any` 中任一关键词
6. **副作用**：有 `after.products_count` 时 `GET /products` 的条数等于它

## 4. 首批 8 条样本与覆盖点

| id | 类别 | 覆盖 |
|---|---|---|
| single_get_price | 单步查询 | 基本工具调用 + 读参数 |
| single_get_missing | 单步查询 | 404 分支（allow_status:404） |
| list_filter_price | 列表查询 | 可选参数过滤 + 内容关键词 |
| multi_create_cheaper | 多步依赖 | 第 1 步 99 → 第 2 步参数 89（arg_equals） |
| create_invalid_price | 非法参数 | 接口 400 被如实报告（allow_status:400） |
| delete_and_verify | 副作用 | delete_product + after 条数=1 |
| no_tool_needed | 不该调工具 | must_not_call 4 工具全列 + 1 步结束 |
| list_then_delete_cheapest | 多步顺序 | list → 找最低 → delete id=2 → 再 list + 副作用 |

## 5. 实际运行结果（2026-12-23，真 DeepSeek + mock）

```
评测集: 8 条 | mock: http://127.0.0.1:5000 | 门槛: 80%
single_get_price             PASS  steps=2  tools=get_product  4.4s
single_get_missing           PASS  steps=2  tools=get_product  2.8s
list_filter_price            PASS  steps=2  tools=list_products  3.7s
multi_create_cheaper         PASS  steps=3  tools=get_product,create_product  7.1s
create_invalid_price         PASS  steps=2  tools=create_product  3.1s
delete_and_verify            PASS  steps=2  tools=delete_product  3.7s
no_tool_needed               PASS  steps=1  tools=-  1.5s
list_then_delete_cheapest    PASS  steps=4  tools=list_products,delete_product,list_products  8.0s
汇总: 8/8 passed, 通过率 100.0%
达到门槛 80% -> exit 0
```

观察：
- `list_then_delete_cheapest` 模型调了两次 `list_products`（删前找最低、删后确认剩几个），`steps=4` 正好在 `max_steps=4` 内——**步数是会变化的**，上限要留余量；
- 单条耗时 1.5–8s，8 条约 35s；真实模型跑评测的成本主要来自"多步 × 每条"；
- 每条样本开始前会 `POST /reset`，**会清空 mock 里你手工造的数据**（跑完只剩最后一条样本的 setup 状态）。

## 6. 破坏实验（验证评测真的会红）

把 `multi_create_cheaper` 的 `arg_equals` 改成 `equals: 888`，跑：

```
multi_create_cheaper         FAIL  steps=3  tools=get_product,create_product  6.6s
    - create_product.price 期望 888，实际 [89]
汇总: 0/1 passed, 通过率 0.0%
未达到门槛 100% -> exit 1
```

改回 `89` → 恢复 PASS。说明判分是活的，不是"跑完就打印通过"。

## 7. 定位与纪律

- `evals/` **不放 `testcases/`**：它要真实调模型、每条 2–4 次调用、会 reset 数据，不适合每次 push 的 CI；第 5 课单独挂定时/手动 workflow。
- 评测发现某条 FAIL 时，先看 trace：是样本描述不清、期望写错，还是 Agent 真不行——**不要为了过而改期望**。
- 这条命令适合收进简历：`python evals/run_eval.py` → 8 条样本、通过率、分类统计、exit 1 门槛失败。

## 8. 下一步（第 2 课：内容层）

- 关键词只能粗判"说了 99"，判不了"说得对不对/全不全"；
- 加 **要点命中**（expected_points: ["id=1", "价格 99", "库存 5"]，按比例给分）+ **LLM-as-judge**（给 rubric 让模型打分，输出 JSON，本地校验分数范围）；
- 评测集扩到 30–50 条（含内容题、边界题）。

## 9. 自测 9 题（题目 + 答案）

> 2026-12-28 讲解版（用户隔了 5 天遗忘，先复述本课后逐题讲解；未闭卷作答，仍欠一次闭卷复测）。

**1. 为什么 Agent 评测不能像接口测试那样只写一个 `assert` 比较 `final` 文本？哪些东西是确定的、可以拿来断言？**
`final` 是模型生成的自然语言，同一任务每次措辞不同，也可能说错；程序记录的 `trace` 才是客观事实：调了哪些工具、参数填了什么、状态码多少、走了几步、副作用有没有发生。`final` 只能做粗检查（关键词）；deterministic 的断言都在 `trace` 上。破坏实验证明：`description` 改成"删除"时 `final` 说"已删除"，`trace` 里只有 `GET`——只看 `final` 会误判。

**2. `setup` 为什么必须"先 `POST /reset` 再按顺序 POST products"？不 reset 会怎样？多步样本里的 `id=2` 是怎么保证的？**
mock 是文件型 SQLite，数据会累积。不 reset 会残留上一条样本和手工数据，id 编号、条数、列表结果都不确定，`arg_equals` / `after.products_count` / 列表断言会误判。`id INTEGER PRIMARY KEY` 无 AUTOINCREMENT，清空后新插入从 1 重新编号，按 `products` 列表顺序 POST：第 1 个是 `id=1`、第 2 个是 `id=2`，所以样本里可以写死 id。

**3. `must_call` 和 `arg_equals` 分别断言什么？`{tool: create_product, arg: price, equals: 89}` 里的 `89.0 == 89` 为什么算过？**
`must_call`：该工具至少要在 `trace` 中出现一次（集合包含）；`must_not_call` 反之。`arg_equals`：`trace` 里 `name == tool` 的任一次调用，`args[arg] == equals`。Python 中 `89.0 == 89` 为 `True`（int/float 数值相等），JSON 只有一种 number 类型。

**4. `allow_status` 默认允许什么？`single_get_missing` 为什么必须写 `[404]`、`create_invalid_price` 为什么写 `[400]`？如果 trace 里 `status=0` 会怎样？**
默认只允许 2xx/3xx（`200 <= status < 400`）。查 `id=999` 预期接口返回 404（not found），不写 `[404]` 这条就 FAIL；创建 `price=-5` 预期 400（参数非法），同理要允许。`status=0` 不是 HTTP 码，是 `execute_tool` 标记的"工具请求异常/参数错，没执行成功"，不在 2xx 里 → 默认 FAIL（不建议加进 allow_status）。

**5. `after.products_count` 查的是什么？为什么光看到 trace 里有 `delete_product` 且状态 200 还不够，还要再查条数？**
查跑完后 `GET /products` 的条数是否等于期望，验证真实副作用。trace 里有 `delete_product` + 200 只说明"某次删除请求成功"，不能保证删的是对的那条（要配 `arg_equals: delete_product.id == 2`），也不能保证最终状态对（可能又建回来、接口自身有 bug）。

**6. 评测脚本的 exit code 怎么定？`--threshold 0.9` 跑出 7/8（87.5%）会是什么结果？这个机制接进 CI 有什么用？**
汇总 `rate = passed / total`，`rate < threshold` 返回 1，否则 0。7/8 = 87.5% < 90% → 打印"未达到门槛 90% -> exit 1"。接进 CI 后退出码就是门禁：不达标流水线红、拦合入；还能对比改动前后通过率发现退化。

**7. `evals/` 为什么不放进 `testcases/`（不要让每次 push 的 CI 跑它）？它和第 5 课要做的 CI 门禁是什么关系？**
它真实调 DeepSeek（每条 2–4 次调用、花钱、慢、有随机性），每条还 `POST /reset` 清 mock 数据，不适合每次 push 的 pytest/CI（应稳定、离线、快）。两层分开：单测（假模型）防代码改坏；真模型评测放第 5 课独立 workflow（定时/手动、注入 `LLM_API_KEY` secret、exit code 门槛）。

**8. 把 `arg_equals` 期望从 89 改成 888 后失败，报错 `create_product.price 期望 888，实际 [89]` 说明是哪一层在起作用？某条样本 FAIL 时的正确排查顺序是什么——能直接改期望让它过吗？**
是行为层的 `arg_equals` 参数断言在拦截（工具调用了、201 也对，就是参数 89 ≠ 888）。排查顺序：① 看 trace（工具、参数、状态码、步数）；② 分辨是样本写错（描述含糊/setup 错/期望错）还是 Agent 做错；③ 是 Agent 错就改 prompt/工具描述后重跑。不能为了过直接改期望——那是"调试卷"，评测失去意义。

**9. 本次 `list_then_delete_cheapest` 的 `tools=list_products,delete_product,list_products`、`steps=4` 说明模型做了什么？为什么 `max_steps` 设 3 这条就会红？**
第 1 步 `list_products` 列全部 → 第 2 步 `delete_product` 删最便宜的 `id=2` → 第 3 步 `list_products` 确认剩 1 个 → 第 4 步汇总回答（3 次工具 + 1 次总结）。`max_steps=3` 时 `steps=4 > 3`，结构层判 FAIL（任务做对了也超步数）——上限要给"自查"留余量。
