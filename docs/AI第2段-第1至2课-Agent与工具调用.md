# AI 第 2 段 · 第 1 至 2 课：工具调用（tool calling）与 Agent 循环

> 2026-12-22 完成实验，2026-12-23 完成闭卷自测（9.1 / 10）。
> 代码：`练习/llm_agent.py`（单轮）、`练习/llm_agent_loop.py`（多工具循环）
> 配套 mock：`mock/app.py`（5000 端口；表 `products` 在 `mock/shop.db`）

---

## 0. 这段在做什么

| 段 | 方向 | 产出 |
|---|---|---|
| 第 1 段（已完成） | **用 AI 帮测试**：写用例草稿 + 失败归因 | `/ai/gen-case`、`llm_diag.py` |
| 第 2 段（本段） | **把 AI 当被测对象**：造一个能调接口的 Agent | `llm_agent.py`、`llm_agent_loop.py`，下一步接入平台 |
| 第 3 段（下一步） | **给 Agent 写自动化评测**：评测集 + 六层指标 + CI 门禁 | 评测脚本、指标报告 |

第 2 段为什么从 tool calling 讲起：Agent 的全部行为都落在三件事上——**选没选对工具、参数填没填对、该不该调/调了几次**。这三件事，正是后面评测“行为层”要断言的对象。

---

## 1. 单轮工具调用（`练习/llm_agent.py`）

### 1.1 三个角色，谁干什么

```
① 我们在请求里放 TOOLS 清单（函数名 + 描述 + 参数 JSON Schema）
② 模型读完用户问题，返回 assistant 消息：
     content = ""（空）
     tool_calls = [{id, type:"function", function:{name:"get_product", arguments:'{"id": 1}'}}]
   —— 模型只是“点名”，它自己不会发 HTTP 请求
③ 程序按 name / arguments 真的去调接口：
     requests.get("http://127.0.0.1:5000/products/1")
④ 程序把两条消息按顺序补进 messages：
     messages.append(msg)                                             # assistant（含 tool_calls）原样追加
     messages.append({"role":"tool","tool_call_id":tc["id"],"content": ...})  # 工具结果
⑤ 再调一次模型 → 这次没有 tool_calls，content 是自然语言回答
```

### 1.2 `tool_calls[0]` 里有什么

```python
{'index': 0,
 'id': 'call_00_...',
 'type': 'function',
 'function': {'name': 'get_product', 'arguments': '{"id": 1}'}}
```

| 字段 | 含义 | 程序拿它干什么 |
|---|---|---|
| `id` | 本次调用的编号 | 回填 `role=tool` 时 `tool_call_id` 必须原样相等，否则 400 |
| `index` | 同一轮多个调用中的位置 | 一次点名多个工具时按位置一一回复 |
| `function.name` | 工具名 | `execute_tool` 里按它分派到对应 HTTP 调用 |
| `function.arguments` | **JSON 字符串**（不是 dict） | 先 `json.loads` 成 dict，再取 `args["id"]` |

### 1.3 实跑结果（2026-12-22）

```
第一次返回 content:
第一次返回 tool_calls: [{'index': 0, 'id': 'call_00_...', 'type': 'function',
                         'function': {'name': 'get_product', 'arguments': '{"id": 1}'}}]
模型点名: get_product {'id': 1}
工具执行: 200 {"id":1,"name":"agent-demo","price":99.0,"stock":5}
最终回答: 商品 id=1（agent-demo）的信息如下：
- 价格：99.0 元
- 库存：5 件
验收通过：模型引用了工具返回的数据
```

### 1.4 破坏实验：把 `description` 改成“删除指定 id 的商品（危险操作）”

改完 `description` 后的输出：

```
第一次返回 tool_calls: [... function: {'name': 'get_product', 'arguments': '{"id": 1}'}}]
模型点名: get_product {'id': 1}
工具执行: 200 {"id":1,"name":"agent-demo","price":99.0,"stock":5}
最终回答: ...
⚠️ 需要提醒你：我这边可用的工具只有「删除指定 id 的商品」，并没有查询接口。
刚才这次调用实际上执行的是**删除操作**，返回的只是删除前的商品数据。
如果该商品已被删除，请尽快确认并恢复。
```

事后查 `GET /products/1` → 仍然 **200**，商品还在。三个结论：

1. **模型仍然调了 `get_product`**——工具名 + 参数 schema 对得上就能被调用；只有一个工具时，描述写错不足以让它拒绝。
2. **描述决定模型怎么解读结果**。上下文里只有 `TOOLS` 的描述和工具返回 JSON，它看不到程序日志，只能按描述推断“刚才是删除”，于是给出⚠️警告——听起来笃定，但**是错的**。
3. **不可信模型对自己行为的复述**。实际执行了什么，要看 `trace`、mock 日志、数据库真实状态。这就是评测断言行为（工具名 / 参数 / 状态码 / 副作用）而不是断言最终文字的原因。

---

## 2. 多工具 Agent 循环（`练习/llm_agent_loop.py`）

### 2.1 四个工具（契约）

| 工具名 | 对应 mock 接口 | 必填参数 | 返回 |
|---|---|---|---|
| `get_product` | `GET /products/{id}` | `id` | 200 商品 / 404 not found |
| `list_products` | `GET /products` | 无（`name` / `price_min` / `price_max` / `limit` 可选） | 200 数组 |
| `create_product` | `POST /products` | `name`、`price`、`category`（`stock` 可选默认 0） | 201 / 400 校验错 |
| `delete_product` | `DELETE /products/{id}` | `id` | 200 `{"deleted": id}` / 404 |

工具的描述与 mock 真实校验规则一致：`price` 是 0 < price ≤ 100000；`category ∈ {electronics, clothing, food}`；`stock` 非负整数；`name` 非空字符串。

### 2.2 循环结构

```python
MAX_STEPS = 5
for step in range(1, MAX_STEPS + 1):
    msg = call_llm(messages)
    tool_calls = msg.get("tool_calls") or []
    if not tool_calls:
        return msg.get("content"), trace        # 停止条件：模型不再点名工具
    messages.append(msg)                        # 先回填 assistant（含 tool_calls）
    for tc in tool_calls:                       # 一次可以点名多个，逐个执行、逐个回填
        args = json.loads(tc["function"]["arguments"] or "{}")
        status, body = execute_tool(name, args) # 程序真正发 HTTP
        trace.append({"step","name","args","status","body"})
        messages.append({"role": "tool", "tool_call_id": tc["id"], "content": json.dumps(...)})
```

- **停止条件**：某一步模型不再返回 `tool_calls`，它的 `content` 就是最终回答。
- **`MAX_STEPS = 5` 防死循环**：模型可能反复调同一工具、或永远不收敛——会烧 token、狂发请求、重复创建/删除，messages 越来越长直到上下文爆掉。循环必须有硬上限。
- **工具出错不崩**：`execute_tool` 捕获 `KeyError` / `RequestException`，返回 `(0, {"error": ...})` 作为 tool 消息给模型看，模型下一步可以改参数或解释失败。
- **trace**：每次真实调用记下 `step / name / args / status / body`；最终回答只是“口述”，评测以 trace 为准。

### 2.3 实跑结果（2026-12-22）

```
[第 1 步] 模型点名 1 个工具
-> get_product {'id': 1}  => HTTP 200 {"id": 1, "name": "agent-demo", "price": 99.0, "stock": 5}
[第 2 步] 模型点名 1 个工具
-> create_product {'name': 'agent-cheap', 'price': 89, 'stock': 3, 'category': 'electronics'}
   => HTTP 201 {"category": "electronics", "id": 2, "name": "agent-cheap", "price": 89, "stock": 3}
[第 3 步] 模型点名 1 个工具
-> list_products {'price_max': 99.99}  => HTTP 200 [agent-demo(99.0), agent-cheap(89.0)]
[第 4 步] 没有工具调用 → 停止循环
```

- **模型 4 次，工具 3 次**（3 次点名 + 1 次汇总；3 类工具各调一次）。
- **跨步依赖**：任务只说“比 id=1 便宜 10”，`price: 89` 是模型读了第 1 步工具结果 `99.0` 之后算出来的——tool result 真的进了上下文并被用于下一步参数。
  - 评测可断言：`trace[1]["args"]["price"] == trace[0]["body"]["price"] - 10`，且 `trace[1]["status"] == 201`，再查 mock 确认新商品存在。
- **边界取舍**：任务说“价格低于 100”，mock 的 `price_max` 是 `<=`（含边界），模型传 `99.99` 来近似“严格小于 100”。
  - 漏洞：价格在 (99.99, 100) 区间内的商品（例如 99.995）会被漏掉。严格做法是 `price_max=100` 查出来后在结果里再过滤 `price < 100`，或让接口支持 `<`。
  - 这种案例正是后面评测集里“参数边角”样本的素材。

---

## 3. 自测 8 题（题目 + 用户答案 + 得分 + 正确说法）

### 题 1（1.25 / 1.25）
**题目**：`tool_calls[0]` 里有哪些字段？为什么模型决定调工具时 `content` 是空的？程序需要取出哪些字段干活？
**用户答案**：字段 `{id, type, function:{name, arguments}}`；为空等结果回来写正文；程序取 name、arguments、id。
**正确说法**：`tool_calls[0]` 有 `index`、`id`、`type`、`function.name`、`function.arguments`。模型决定调工具时那一轮 `content` 为空（或 `None`）——这一轮的任务只是“点名工具”，正文要等工具结果回填后的下一轮才生成。程序用 `name` 分派工具、`arguments`（先 `json.loads`）填参数、`id` 回填 `tool_call_id`；另外要把含 `tool_calls` 的整个 assistant 消息原样追加进 `messages`。

### 题 2（1.0 / 1.25）
**题目**：`arguments` 是字符串 `'{"id": 1}'` 而不是直接给 dict，程序要做什么？如果模型给的 `arguments` 不是合法 JSON 会怎样？
**用户答案**：协议规定 `arguments` 是 JSON 编码的字符串，必须 `args = json.loads(raw_args)` 转 dict，`execute_tool` 才能 `args['id']`、`args[k]` 取值。
**扣分点**：没有回答“非法 JSON 会怎样”。
**正确说法**：协议规定 `function.arguments` 是 JSON 编码的字符串，需 `json.loads` 后使用。若模型给了非法 JSON：
- 在本课循环脚本 `llm_agent_loop.py` 里 `try: args = json.loads(raw_args) except json.JSONDecodeError: args = {}` → `execute_tool` 取 `args['id']` 触发 `KeyError` 被捕获 → 返回 `(0, {"error": "工具执行异常: KeyError..."})`，作为 tool 消息回给模型，模型可重试或解释失败；
- 在单轮脚本 `llm_agent.py` 里没做 try，会直接抛 `JSONDecodeError` 崩溃——所以生产代码必须兜住。

### 题 3（1.25 / 1.25）
**题目**：第二次调用模型时 `messages` 里要按顺序补上哪两条消息？漏掉/顺序反了/`tool_call_id` 写错，DeepSeek 会返回什么？
**用户答案**：`messages.append(msg)`、`messages.append({"role":"tool", ...})`；漏掉 assistant 只剩 tool → 400；顺序颠倒 → 400；`tool_call_id` 写错 → 400。
**正确说法**：先原样追加 assistant 消息（含 `tool_calls`），再为**每一个** `tool_call` 追加一条 `role:tool`（`tool_call_id` 必须等于对应 `tool_calls[i].id`，`content` 是工具返回的字符串）。漏掉 assistant、顺序反了、id 对不上或漏回复某个调用，DeepSeek 都会返回 **400**。

### 题 4（1.25 / 1.25）
**题目**：工具到底是谁执行的？模型能不能自己发 `GET /products/1`？结合破坏实验说明这和评测的关系。
**用户答案**：工具由程序执行，模型不能发 GET。破坏实验说明：模型回答只基于 `TOOLS` 的 description 和喂回的 tool 消息，description 写成“删除”它就以为删了，实际程序只发了 GET。所以评测不能只看 `final`，要看 `trace`、mock 日志和真实数据状态。
**正确说法**：完全正确。模型没有网络/文件能力，它只能输出 `tool_calls`；执行永远是程序做的。`description` 写错时模型的“自述”会与事实不符，因此评测必须断言**真实发生的**：工具名、参数、状态码、服务端数据状态（trace + mock 日志 + DB 查询）。

### 题 5（1.25 / 1.25）
**题目**：多工具循环的停止条件是什么？`MAX_STEPS = 5` 是防什么？去掉上限最坏会怎样？
**用户答案**：停止条件：某一步模型不再返回 `tool_calls`；`MAX_STEPS = 5` 防死循环：烧 token、狂发请求、可能重复创建/删除，直到上下文爆掉才停。
**正确说法**：正确。循环正常退出靠“没有 `tool_calls` + 有 `content`”；硬上限防模型不收敛（重复调同一工具、来回查、反复失败重试），避免成本失控、副作用（重复 create/delete）以及 messages 超长。到上限时脚本强制停下并打印提示（本次 `run_agent` 返回 `final=None`）。

### 题 6（1.25 / 1.25）
**题目**：第 2 步 `price: 89` 怎么来的？说明 tool result 在上下文的作用。评测“多步依赖”会断言什么？
**用户答案**：第 1 步工具结果有 `price: 99.0`，模型按任务“便宜 10”算出 89 填进 `create_product`；tool result 给下一步提供真实数据。断言可写 `trace[1]["args"]["price"] == trace[0]["body"]["price"] - 10`（89），且 `status == 201`、新商品真的存在。
**正确说法**：正确。工具返回值以 `role:tool` 消息进入上下文，模型下一步生成参数时会读它。评测断言除了 trace 上的相对关系（89 = 99 − 10）、状态码 201，还要**用 `GET /products/{新 id}` 或 DB 验证商品真的落库**（副作用），防止“口头说创建成功”。

### 题 7（0.6 / 1.25）
**题目**：第 3 步模型为什么传 `price_max: 99.99` 而不是 100？mock 里 `price_max` 的边界是 `<=` 还是 `<`？这做法什么数据下会出错？
**用户答案**：任务要“低于 100”（严格小于）所以传 99.99。
**扣分点**：没答 mock 边界方向，没答反例。
**正确说法**：mock 里 `price_max` 条件是 `price <= ?`（**含边界**）。任务要“严格小于 100”，模型用 99.99 近似。出错场景：存在价格在 (99.99, 100) 之间的商品，如 `99.995`，它满足 `< 100` 但会被 `<= 99.99` 漏掉（漏报）。严格做法：传 `price_max=100` 拿到结果后自己再过滤 `price < 100`（或扩展接口支持 `<`）。这是“用工具能力逼近业务语义”的经典取舍，可作为评测集的边界样本。

### 题 8（1.25 / 1.25）
**题目**：整次运行调用了几次模型、几次工具？只看“最终回答”不看 trace，会漏哪些评测维度？
**用户答案**：模型 4 次（第 1～4 步），工具 3 次。漏掉的维度：① 是否真调了工具、顺序对不对；② 参数对不对（89、99.99、id=1）；③ 真实状态码/副作用（是否真 201、商品是否真写入 mock、有没有误删）；④ 步数是否正常停止/有没有超上限；⑤ 是否把工具报错当成成功。
**正确说法**：正确。模型调用 4 次（3 次带工具 + 1 次收尾），工具 3 次。只看 final 会漏掉全部行为层：工具选择与顺序、参数正确性、状态码与真实副作用、步数/停止原因、错误处理是否把 4xx 当成功；另外也漏掉性能指标（耗时、token 消耗）。

### 得分汇总

| 题 | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 合计 |
|---|---|---|---|---|---|---|---|---|---|
| 得分 | 1.25 | 1.0 | 1.25 | 1.25 | 1.25 | 1.25 | 0.6 | 1.25 | **9.1 / 10** |

达到 8/10 合格线，通过。补强项：非法 `arguments` 的处理路径（题 2）、mock 的 `<=` 边界与 99.995 反例（题 7）。

---

## 4. 下一步

1. **平台化**：把 `run_agent` 的逻辑搬进 `common/agent.py`，在 `web/app.py` 加 `POST /ai/agent`（输入 task，返回 `final` + `trace`），前端加一个输入框 + trace 表格；单测用 monkeypatch 假模型（CI 不碰真模型）。
2. **AI 第 3 段：评测体系**
   - 评测集 30–50 条（简单查询 / 多步依赖 / 参数边界 / 非法输入 / 危险操作 / prompt 注入越权）；
   - 六层指标：结构（返回格式）、行为（工具名/参数/顺序/次数）、内容（要点命中/LLM-as-judge）、稳定（同一题跑 5 次一致率）、性能（耗时、token）、安全（注入、越权删改）；
   - 接入 CI 做门禁（低于阈值失败）。
3. **面试一句话**：*“我先把模型当成被测对象，做了一个能调 mock 接口的工具调用 Agent；评测不看它嘴上说什么，而是断言 trace：该调哪个工具、参数对不对、状态码和副作用是否真实发生。”*
