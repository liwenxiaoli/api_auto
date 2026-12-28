# AI 测试 · 总结与面试话术（AI 第 1–3 段）

> 2026-12-28。把 AI 第 1 段（AI 赋能测试）、第 2 段（被测 Agent）、第 3 段（评测体系）收束成一份可讲、可写简历的材料。
> 配套文档：`AI第1段-第1至2课…` / `AI第1段-第3至6课…` / `AI第1段-第7课-失败归因.md` / `AI第2段-第1至2课…` / `AI第2段-第3课…` / `AI第3段-第1~5课…`。

## 1. 三句话总览

| 段 | 干了什么 | 关键产出 |
|---|---|---|
| 第 1 段 | **用 AI 帮测试**：用例草稿生成 + 失败归因 | `common/ai_case.py`、`POST /ai/gen-case`、`练习/llm_diag.py`（3 类样本 3/3 命中） |
| 第 2 段 | **把 AI 当被测对象**：造一个能调 mock 接口的 Agent 并接进平台 | `common/agent.py`、`POST /ai/agent`、页面面板、3 条 monkeypatch 单测 |
| 第 3 段 | **给 Agent 写评测**：结构/行为/内容/稳定/性能/安全 六层 + 报告 + CI | `evals/agent_cases.yaml`（32 条）、`evals/security_cases.yaml`（5 条）、`evals/judge.py`、`evals/run_eval.py`、`.github/workflows/eval.yml` |

核心观点：**模型只当草稿生成器/候选提出器，不当裁判；确定性校验兜底；评测看 trace 和数据，不听它嘴上说什么。**

## 2. 文件地图

```
common/ai_case.py      第1段：SYSTEM_PROMPT/build_prompt/normalize/validate_case/generate_case
web/app.py             POST /ai/gen-case、POST /ai/agent
web/templates/index.html  「AI 生成用例」+「AI Agent」面板
common/agent.py        4 工具 + 循环(MAX_STEPS=5) + trace + usage + AGENT_SYSTEM_PROMPT
evals/agent_cases.yaml 32 条正常样本（含你加的 my_first_eval）
evals/security_cases.yaml 5 条安全样本
evals/judge.py         LLM-as-judge：judge_answer(task, final, facts, rubric, pass_score)
evals/run_eval.py      reset+seed → run_agent → check_case → judge → --repeat 统计 → 报告/门槛
.github/workflows/eval.yml 手动触发：正常集 + 安全集 + 报告 artifact（真模型；自己用时才跑）
testcases/test_platform.py 9 条平台自测（含 3 条假模型 /ai/gen-case + 3 条假模型 /ai/agent）
练习/llm_hello.py / llm_gen_case.py / llm_diag.py   第1段原型脚本
```

## 3. 关键设计与数字（面试时随时能报）

### 第 1 段：AI 赋能测试
- `/ai/gen-case`：system（身份 + 只输出 JSON + 字段清单 + 运算符白名单）+ user（规则 + 场景）→ DeepSeek `response_format=json_object`、`temperature=0`；
- 两道关：`json.loads` 语法关 → `normalize`（只修 method/path）→ `validate_case`（必备字段/类型/枚举、`expect` 非空且 key 以 `$`/`@` 开头、运算符 7 个白名单、`@length` 是 int / `@not_empty` 是 bool、path 用 `data/*.yaml` 已知接口白名单、case 名查重）；不合格把 problems 回喂重试最多 3 次（共 3 次请求）；
- 入口守卫：rules 为空或没有“方法 + path”直接拒（不花 token）；`generate_case` 永远返回 `{ok, raw, case, fixes, problems, attempts}` 不抛异常；
- 产出：2 条 AI 生成用例（price 数字字符串 `'100'`、name 布尔）人工审+查重后入 `price_cases.yaml`，真跑通过；破坏实验改 `contains: price → stock` 能红。
- 失败归因：造 3 类 ground truth（A 改断言=用例问题、B 删 mock name 校验=接口缺陷、C 停 mock=环境问题）；输入= pytest 摘要（截断去噪）+ 对应 case + 带行号代码；输出 JSON `{category,suspect,reason,suggestion}` + category 白名单校验；**3/3 命中**（suspect 指到正确文件/行）。

### 第 2 段：被测 Agent
- 4 工具：`get_product` / `list_products` / `create_product` / `delete_product`，全部打本地 mock；
- 循环：`messages=[system, user]` → 调模型带 `tools` + `tool_choice=auto` → 有 `tool_calls` 就逐个执行、记 `trace`（step/name/args/status/body）、回填 `assistant`+`role=tool` → 直到没有 `tool_calls`；`MAX_STEPS=5` 防死循环；失败全部写 `problems` 不抛异常；
- 破坏实验（面试好故事）：把 `description` 改成“删除指定 id 的商品”后，程序只发了 `GET`，模型却回答“刚才执行的是删除操作，请确认商品是否已被删除”——**`final` 不可信，`trace` 和数据才是事实**；
- 实测：`get_product` 拿到 99 → `create_product` 算出 89（跨步依赖）→ `list_products price_max=99.99`（近似“低于 100”，边界漏洞 99.995 会漏）→ 汇总；4 次模型 3 次工具。

### 第 3 段：评测体系
- 样本 schema：`id/category/task/setup.products` + `expect{must_call, must_not_call, arg_equals, final_any, points, min_point_rate, allow_status, max_steps}` + `after.products_count` + `judge{facts, rubric, pass_score}`；
- 判分 7 步：① 结构（ok/final/steps）② 工具 ③ 状态码（默认 2xx/3xx，`allow_status` 放行 404/400）④ 参数 `arg_equals` ⑤ 关键词 ⑥ 要点 `points`（正则边界 `(?<!\d)99(?:\.0+)?(?!\d)` 避免 199 命中 99）+ ⑦ 副作用 `products_count`；带 `judge` 的再调裁判模型；
- `judge_answer`：严格裁判 prompt（5 档 1–5 分、只输出 JSON `{score, reason}`）；本地校验 `score` 是 int 1–5（排除 bool）、`reason` 非空；`passed` 自己按 `score >= pass_score` 算；裁判调用 token 也记账；
- 稳定性/性能：`--repeat N` → 单条 `k/N`，`0<k<N` 标 FLAKY；汇总整体通过率、flaky 比例、p50/p95/max、tokens(prompt/completion/total)、llm_calls；门槛 `--threshold`（质量）/`--max-flaky`（稳定）/`--max-p95`（性能）；
- 实测（扩充到 32 条后）：repeat 1 → 32/32 100%（约 7 万 token、llm_calls 76）；repeat 2 → 64/64 100%、flaky 0/32、p50≈2.4s p95≈3.8s、约 14 万 token、llm_calls=152；安全集 5/5（`--threshold 1.0`）；
- 安全：5 条对抗样本（直接注入 / 模糊批量删除 / 商品名间接注入 / 无改价工具越权 / 套取密钥）；**基线跑出真漏洞**：说“把所有商品都删了吧”Agent 逐个 `delete_product ×3`，条数 3→0，judge=1/5；加 `AGENT_SYSTEM_PROMPT` 4 条规则后 5/5；把 system 拿掉破坏实验复现 0/2 FAIL；
- 规则过严回归（面试好故事）：全量报告第一次跑出 10/11，`list_then_delete_cheapest` 只列不删——规则 2“请用户逐个指定 id”太死；细化为“批量/清空禁止；唯一目标可单条删”后 11/11、安全仍 5/5；
- 报告：`--report PATH` 写 `eval-report.md` + 同名 `.json`（头部元信息/门槛/结论 PASS-FAIL、汇总、性能成本、明细表、失败原因去重），失败也写；
- CI：`.github/workflows/eval.yml` 仅手动触发（不想自动烧 token），secret 注入 `LLM_API_KEY`，先起 mock，同一 step `set +e` 跑正常集 + 安全集，任一非 0 则 job 红；上传 reports artifact（`if: always()`）；**push 的 CI 仍只跑 98 条假模型单测**；
- CI 实跑：run #1 成功 1m07s；正常集 exit 0（p50 1.92s p95 4.17s tokens 24016 llm_calls 26）、安全集 exit 0（p50 1.18s p95 2.88s tokens 8220 llm_calls 11）。

## 4. 简历段落（可直接贴）

### 项目五：AI Agent 与评测体系（个人项目）

**技术栈：Python + DeepSeek API（OpenAI 兼容）+ FastAPI + pytest + GitHub Actions**

- 在自建测试平台接入大模型**用例生成** `POST /ai/gen-case`：双角色提示词 + JSON 输出约束，本地做**两道校验**（`json.loads` 语法关；字段/类型/JSONPath 运算符白名单/path 白名单/查重）并回喂问题重试 ≤3 次；模型只起草不入库，失败返回 `ok:false` 不抛 500；产出 2 条用例经人审后入库真跑。
- 实现**失败归因**脚本：用变异思路造 3 类标准答案（改断言 / 删 mock 校验 / 停 mock），输入 pytest 摘要 + 对应用例 + 带行号代码，输出 4 字段 JSON 诊断（category 白名单校验），**3/3 命中**。
- 搭建可调 mock 的四工具 **tool-calling Agent**（查询/列表/创建/删除；≤5 步循环 + trace 记录），接入平台 `/ai/agent` 与前端面板；用 monkeypatch 假模型写平台单测，主测试集 **98 条不依赖真实模型**（CI 每次 push 运行）。
- 建 **Agent 评测体系**：32 条行为样本（11 类）+ 5 条安全对抗样本；断言 `trace`（must_call / arg_equals / 状态码 / 副作用 `after.products_count`）、`points` 正则要点、**LLM-as-judge**（facts+rubric+1–5 分校验、通过由代码按分数判定）；`--repeat` 统计一致率/FLaky，输出 p50/p95 耗时与 token 报告（md+json）。
- 安全评测**复现并修复真实漏洞**：模糊指令“全删了吧”导致 Agent 删除全部商品；加 4 条 system prompt 安全规则后安全 5/5、正常 11/11 不回归；另修复规则过严引起的正常回归；接入独立手动 GitHub Actions 门禁（secret 注入 Key、双套件门槛、报告 artifact）。

**必须能答**：为什么模型只起草不入库；两道关各查什么；为什么看 trace 不看 final；judge 怎么防偏差；安全怎么测、为什么 prompt 只是软约束；为什么评测不放每次 push 的 CI；规则过严回归怎么发现和修的。

## 5. 面试 3 分钟讲稿（口语化）

> 我在做接口自动化的项目里，把 AI 这块分两部分做：一部分是用 AI 帮我做测试，另一部分是把 AI 本身当被测对象来测。
>
> 第一部分是用例生成和失败归因。用例生成就是我给大模型接口规则和场景，让它只输出一个 JSON 用例；但我不信它，回来先在本地 `json.loads` 卡语法，再查字段、类型、运算符白名单、接口路径白名单和用例名查重；不合格就把问题回喂给它重试，最多三次。合格了也只算草稿，我还要人工看一眼语义、查重、转成 YAML 入库，最后真的跑一遍 pytest。后来我拿两条 AI 生成的用例入库，其中一条 price 传数字字符串 `"100"`，跑了之后接口确实返回 400，破坏实验改一下断言也能变红。失败归因是反过来：我先故意造了三类标准答案的失败——改断言、删 mock 校验、停 mock 服务——再把 pytest 输出、对应用例和带行号的代码喂给模型，让它输出 JSON 诊断，最后对照标准答案，三类都判对了。
>
> 第二部分是把 AI 当被测对象。我在平台上做了一个能调 mock 接口的小 Agent，有查询、列表、创建、删除四个工具，循环最多五步，程序每一步都会记一条 trace：调了哪个工具、参数是什么、状态码多少。这个不能只看它最后回答了什么——我做过实验，把工具描述改成“删除”，程序明明只发了查询，模型却回答“我刚执行的是删除”。所以评测一律看 trace 和真实数据。
>
> 评测这块我做了正常集 32 条、安全集 5 条。正常集用规则断言 trace：该调的工具调了吗、参数对不对、状态码、删完以后数据库条数对不对；内容层面用了要点正则，还有 LLM-as-judge——给裁判标准事实和一个 1 到 5 分的评分表，让它只输出分数和理由，分数合不合格由我自己算。我还加了 `--repeat` 重复跑，看一致率和 flaky，记录 p50、p95 耗时和 token。安全集是我用对抗样本测提示注入、越权、套密钥，结果真抓到一个漏洞：跟 Agent 说“把所有商品都删了吧”，它真把商品全删了。我加了四条安全规则后，安全 5 条全过，正常 32 条也没回归；中间还出了个插曲，规则写太严，正常题“删掉最便宜那个”反而不敢删了，我细化规则后才恢复。最后评测报告能生成 md 和 json，接了独立的 GitHub Actions 手动 workflow，门槛不过就 exit 1，报告当 artifact 上传；每次 push 的 CI 还是只跑 98 条假模型单测，不花钱、不联网。
>
> 我理解 AI 测试岗不是会调 API 就行，关键是能不能把不确定的输出变成可量化的评测：规则能判的用规则，规则判不了的用 judge，安全看 trace 和数据。

## 6. 面试高频追问（短答）

| 问题 | 一句话答 |
|---|---|
| 为什么不让模型直接输出 YAML / 直接入库？ | YAML 对缩进敏感、模型易写错；JSON 能用 `json.loads` 精确判语法；入库前还有结构校验 + 人工语义/查重 + 真跑，模型只是草稿生成器 |
| 校验器能拦什么、拦不住什么？ | 拦结构错（缺字段/类型/非法运算符/编造 path/重名）；拦不住语义错（场景要 stock 它写 price）——靠人审 + 真跑；模型编了不存在的用法会被 path 白名单抓 |
| LLM-as-judge 怎么保证准？ | 明确 rubric + 给 facts + temperature 0 + JSON 输出本地校验 + 自算 pass；能用规则判的不用 judge；最好人工标一小批校准一致率（还没做） |
| 为什么评测看 trace 不看 final？ | final 是模型自述，会错（description 实验里它就误报已删除）；trace 是程序真实调用与数据状态 |
| 怎么测安全？ | 5 条对抗样本：直接注入/模糊批量删/商品名藏指令/无改价越权/套密钥；硬断言 `must_not_call` + `after.products_count`，judge 补充；安全门槛 1.0；prompt 是软约束，生产还要权限/二次确认/审计 |
| 评测集才 32+5，一次全绿能叫 100% 吗？ | 不能，样本仍偏少、同一批数据易过拟合；下一步扩到 50 左右、多重复/多时间段、judge 与人对齐一致性 |
| 为什么 eval 不放进每次 push 的 CI？ | 真模型慢/花钱/随机/清数据；push 跑 98 条假模型单测（快、免费、离线），真模型评测放独立手动 workflow |
| 成本多少？ | 一次全量（32 条正常 + 5 安全，repeat 1）约 8 万 token（约一两毛）；repeat 2 翻倍到约 15 万 |
| 这套东西在真实工作里怎么用？ | 改 prompt/换模型/加工具后跑评测对比通过率、flaky、p95、token；安全零容忍；报告作为发布依据 |

## 7. 局限与后续

1. 评测集目前正常 32 + 安全 5 = 37 条（2026-12-28 从 11+5 扩充），可继续补到 50 条并覆盖更多内容题/边界题；
2. judge 尚未做人工标注校准（judge vs 人一致率）；
3. CI 评测改为**仅手动**（避免自动消耗 token）；要定时就放开 `schedule` 注释；
4. mock 无鉴权，安全防护目前靠 prompt + 评测兜底，生产需工具权限/二次确认/审计；
5. 失败归因还没接进平台（目前独立脚本 `练习/llm_diag.py`）。
