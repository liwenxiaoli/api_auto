# api_auto —— 接口自动化练习项目

![冒烟测试](https://github.com/liwenxiaoli/api_auto/actions/workflows/smoke.yml/badge.svg)
![全量回归](https://github.com/liwenxiaoli/api_auto/actions/workflows/api-test.yml/badge.svg)

用 `requests + pytest + yaml` 搭的接口自动化框架。靶子最初是公开练习站
[escuelajs](https://api.escuelajs.co)，该站 2026-11-26 起 TLS 失效，
现已把**全部用例迁到自建的本地 mock 服务**（`mock/app.py`，Flask + SQLite），项目自包含、可复现。

**59 条用例，接口用例全部数据驱动**：用例只描述"调什么、期望什么"，执行逻辑写在框架里。

其中 6 条是**数据库校验用例**（`test_db.py`）：除了断言接口响应，还会绕过接口直连数据库，
确认数据真的落库了 —— 跑这部分需要先启动本地 mock 服务（见文末"数据库校验"章节）。

另有 4 条挂了**结构契约校验**（`schemas/*.json`）：整份响应必须符合声明的 JSON Schema，
用来抓"后端把字段改名/改类型/删字段"这类结构变更（见文末"结构契约校验"章节）。

| 用例文件 | 数据文件 | 条数 |
|---|---|---|
| `test_auth.py` | `data/auth_cases.yaml` | 5（登录成功/失败、缺字段、带 token、不带 token） |
| `test_product.py` | `data/product_cases.yaml` | 8（分页、关键字、详情、404、创建+查询） |
| `test_extract.py` | `data/extract_cases.yaml` | 6（extract 关联 + 热加载 + 清理） |
| `test_price.py` | `data/price_cases.yaml` | 6（等价类 + 边界值：负数/零/非数字/上限/上限+1/超大数） |
| `test_db.py` | `data/db_cases.yaml` | 6（**数据库校验**：创建查得到、删除查不到、删不存在/重复删/删后查 404、**三条失败不落库**） |
| `test_sign.py` | — | 7（签名工具单测，不联网） |
| `test_my_first.py` | — | 4（第 1 课手写用例，保留作对比） |
| `test_practice.py` | `data/practice.yaml` | 2（闭卷重建练习，保留作对比） |

## 怎么跑

```bash
# 装依赖（系统 Python 已装全的话可跳过）
pip install -r requirements.txt

# 跑全部用例（必须先起 mock 服务，见上方命令）
pytest --env=mock

# 只跑登录模块
pytest testcases/test_auth.py

# 只跑冒烟（5 条核心正向链路，提代码时跑这个）
pytest -m smoke

# 跑回归（冒烟以外的全部）
pytest -m "not smoke"

# 切环境跑（配置在 config/config.yaml；dev/test 已不可用，日常用 mock）
pytest --env=mock

# 并发（实测 12.7s → 6.5s）—— 但 mock 全量不要并发，共享 shop.db 会互相干扰
pytest -n 4 -m "not smoke"

# 一键跑 + 出 Allure 报告（推荐：会先清掉上一轮的旧结果）
python run.py
python run.py --env=test
python run.py --case testcases/test_extract.py

# 全部用例都跑本地 mock（59 条），必须先起服务：
python mock/app.py                    # 终端 A，看到 Running on http://127.0.0.1:5000
pytest --env=mock                     # 终端 B，全量 59 条
pytest -m mock --env=mock             # 只跑打了 mock 标记的（相当于全量，除 7 条纯函数单测）
pytest -m smoke --env=mock            # 只跑冒烟 5 条
```

> ⚠️ 先起 mock 再跑：`--env=mock` 只是把 base_url 指到 `127.0.0.1:5000`，
> 服务没起会得到一堆 `ConnectionError`。

> ⚠️ mock 服务**只开一个**：多个进程同时读写同一个 `shop.db` 会撞 SQLite 写锁，
> 报 `database is locked` / `unable to open database file`。

> 说明：本机的 `D:\python\python.exe` 已经装好了全部依赖，
> PyCharm 里把解释器选成它就能直接跑，不用新建虚拟环境。

## 用例分级（marker）

真实团队里不会每次都跑全量：开发提 PR 只跑**冒烟**（几分钟出结果），
每天定时跑**全量回归**。做法是用标记把用例分层：

```yaml
# data/auth_cases.yaml
- case: 正确账号登录成功
  marks: [smoke]        # 加一行就是冒烟用例
  request: ...
```

```bash
pytest -m smoke          # 只跑标了 smoke 的（当前 5 条）
pytest -m "not smoke"    # 跑其余的（36 条）
pytest --env=mock        # 全量 59 条（先起 mock 服务）

# mock 标记：迁移期用来圈定"能跑本地 mock 的用例"，
# 现在 34 条接口用例都已在 mock 上，只剩 7 条纯函数单测不带这个标记。
pytest -m mock --env=mock
```

> `mock` 这个标记名和 `--env=mock` 撞名纯属巧合，两者无关：
> `-m` 是**筛选用例**，`--env` 是**选 base_url**。

**数据驱动下有个坑**：一个测试函数要吃一整份 yaml，标记写在函数头上会让
**整份 yaml 全部变成 smoke**，等于没分级。所以标记写在 yaml 的每一条数据里，
由 `common/yaml_util.py::load_cases` 转成 `pytest.param(case, marks=..., id=...)`
挂到单条数据上。

标记必须在 `pytest.ini` 里注册（`addopts` 里有 `--strict-markers`，
不注册就报 `'smoke' not found in markers configuration option`）：

```ini
markers =
    smoke: 冒烟用例，每次提代码都要跑
    regression: 回归用例，全量跑
    mock: 只能跑本地 mock 环境（--env=mock），公网跑必然失败
```

> 注册的另一个作用是**防"假绿"**：没有 `--strict-markers` 时，
> yaml 里把 `smoke` 拼成 `somke`，pytest 会静默新建一个标记，
> 结果 `pytest -m smoke` 一条都选不中却**全绿通过** —— 你以为冒烟过了，其实一条没跑。
> 开了严格模式会当场报 `'somke' not found in markers configuration option`，收集阶段就中断。

## 并发执行（pytest-xdist）

多进程并行，把"干等 HTTP 响应"的时间重叠掉：

```bash
pytest -n 4  -m "not smoke"   # 仅限不碰共享库的用例；mock 全量不要并发，见下方警告
pytest -n auto                # 按 CPU 核数自动开工
pytest -n 0                   # 退回串行（调试单条 / 打断点 / 看 print 时用）
```

> ⚠️ **mock 全量不要加 `-n`**：34 条接口用例共用同一个 `shop.db`，
> 多个进程会互相删数据、数据库断言互相干扰，还会撞 SQLite 写锁。
> 并发原本是拿来覆盖"公网 HTTP 往返"的，本地往返 <1ms，收益接近零、风险却是实打实的。
> CI 已经固定串行。

日常命令就这么记：**`-n 数字` 当成一个开关**，`-n 0` 关掉。

> 为什么**不写进 `pytest.ini` 的 `addopts`**：写死后每次跑单条、打断点都要先起 4 个进程，
> 子进程里断点不可靠、日志也乱。调试时用 `-n 0` 手动退回即可。
> 已经写死在 CI 的回归层命令里（CI 不需要调试，只求快）；**冒烟层故意不加**——
> 只有 5 条，4 个进程各登录一次的开销比省下的时间还多（实测串行 5.1s vs 并发 6.7s）。

### 为什么现在不需要 `--dist loadfile` 了

xdist 是**多进程**，每个 worker 一份内存，**变量池不共享**。早期这套用例靠"上一条用例
第 ④ 步 extract 塞值 → 下一条用例第 ① 步取用"串联，一旦两个用例被拆到不同进程，
下游就会 `KeyError: 占位符 ${xxx} 没有值`。当时靠 `--dist loadfile`（同文件→同 worker）
强行把链条按文件绑住，是一种**绕过去**的做法。

根治办法是**取消"用例之间的隐式依赖"**，两条规则：

1. **公共数据由 session 级 fixture 提供**，不由某条用例顺手塞。
   `conftest.py` 的 `existing_product` 会造一个商品并写入 `product_id / product_title /
   product_price`。session fixture 在**每个 worker 各执行一次**，所以无论用例分到哪个进程，
   池里都有料。
2. **私有的中间变量加文件前缀**，避免跨文件撞键。
   变量池是**全局命名空间**，键名唯一。曾出现 `extract_cases.yaml` 和 `product_cases.yaml`
   都往 `product_id` 写、且两边数据不同（88 元 / 99 元），并发时后写者覆盖先写者 →
   偶发 `期望 99，实际 88`。现在改为 `extract_product_*` / `created_product_*` /
   `db_product_*` 各写各的。

改完的验收（不加 `loadfile`，连跑 5 次）：

| 命令 | 结果 |
|---|---|
| `pytest -q`（串行） | 31 passed |
| `pytest -n 4 -q`（默认 load，连跑 5 次） | **5/5 全绿，31 passed** |
| `pytest testcases/test_extract.py -n 4 -q`（只跑一个文件、强行拆散） | 6 passed |

**遗留约束（仍然成立）**：一条用例如果需要"上一条用例刚造的那条数据"，本质上还是有顺序依赖。
本项目的做法是让这类用例改读 fixture 提供的公共数据，而不是读上一条用例的结果 ——
代价是语义从"查刚创建的那个"变成"查一个已知存在的商品"，用例名已同步改掉。
真需要"创建后立刻查"的闭环，正确做法是把它做成**一条用例**（或用 fixture 里造+清理），
而不是靠两条用例的执行顺序。

> 只快约 2 倍而不是 4 倍，是因为 session fixture **每个 worker 各跑一遍**
> （4 次登录，每次约 2.7s），这部分省不掉。

## 多环境配置

一套代码跑多个环境，切换只靠命令行参数，**不改代码、不改 yaml**：

```bash
pytest --env=test          # 不传则用 config.yaml 里的 default_env
```

```yaml
# config/config.yaml
default_env: dev

environments:
  dev:  {base_url: https://api.escuelajs.co/api/v1, timeout: 15, user: {...}}
  test: {base_url: https://api.escuelajs.co/api/v1, timeout: 30, user: {...}}
  mock: {base_url: http://127.0.0.1:5000, timeout: 10, db_path: mock/shop.db, user: {...}}
```

`mock` 是本地自建服务（见文末"数据库校验"），多出来的 `db_path` 只有它有 ——
`settings.py` 用 `conf.get("db_path")` 读取，没配的环境数据库断言会自动跳过，**不影响原有用例**。

实现在 `config/settings.py` 的 `Config.configure()`：环境不存在直接报
`环境 [xxx] 不存在。可用环境：['dev', 'test']`，绝不静默用默认值。
`conftest.py` 里用 `pytest_addoption` 注册 `--env`、`pytest_configure` 里切换。

跑起来输出第一行就能看到环境：

```
运行环境: test | base_url: https://api.escuelajs.co/api/v1 | timeout: 30
```

## Allure 报告

`run.py` 做了四件事：清掉上轮结果 → 跑 pytest（`--alluredir`）→ 写环境信息 → `allure generate` 出网页报告。
报告在 `reports/allure-report/index.html`。

```bash
python run.py --open      # 出完自动起本地服务并打开浏览器（推荐）
```

> ⚠️ **别直接双击 index.html**：Allure 报告用 fetch 加载 json，
> `file://` 协议会被浏览器拦下 → 打开是白屏。要走 http（`--open` 或 `allure open`）。

报告首页的 ENVIRONMENT 区块会显示这轮跑的环境（run.py 写的 `environment.properties`）。

## 请求签名（sign）

签名规则：去掉空值和 `sign` 本身 → 参数名排序 → 拼 `k1=v1&k2=v2` → 尾部拼密钥 → md5。
实现在 `common/sign.py`（不依赖网络，所以有独立的单元测试 `testcases/test_sign.py`，7 条）。

框架里怎么用？yaml 用例加一个 `sign` 字段，框架自动算好再发：

```yaml
- case: 带签名查询商品列表
  request:
    method: GET
    path: /products
    params: {limit: 2}
  sign:
    secret: my_secret     # 真实项目应从配置/环境变量读，不要写死在 yaml
    on: params            # 对谁签名：params / json（默认 params）
    in: params            # 签名值放哪：params / headers（默认跟 on 一样）
  expect_status: 200
```

日志能看到签名确实被算出来并发出去：

```
签名原始串: limit=2&key=my_secret
签名结果 sign = aa62e28daa4bd9eb1c4222eb7629521d
```

> 签名算错会导致接口全量 401、几十条用例一起红，根本看不出是签名的问题 ——
> 所以签名逻辑单独写单测，接口用例失败时就只需怀疑"参数/环境"，排查范围小一大半。

## CI：GitHub Actions（分层跑）

CI 不是"把用例全跑一遍"。**高频的检查必须便宜，否则没人等它，红了也就没人看。**
所以同一批 59 条用例按 marker 切两层，用两条命令跑：

| 层 | 文件 | 触发时机 | 跑哪些 | 耗时 | 红了怎么办 |
|---|---|---|---|---|---|
| 冒烟 | `.github/workflows/smoke.yml` | 每次 push / 提 PR | `-m "smoke and mock" --env=mock` → 5 条 | ~15 秒 | **拦住合并** |
| 回归 | `.github/workflows/api-test.yml` | 每天 10:00 + 网页手动点 | `--env=mock --reruns 2` → 59 条 | ~30 秒 | 发通知，不拦合 |

设计要点：

- **不是两套用例**：只有一批用例，yaml 里打 marker，用两个 `-m` 表达式筛出两个子集。
  真写两套文件，三个月后两边必然不一致。
- **冒烟必须能单独切出来跑**：所以冒烟层里不能有"依赖前面用例造的数据"的用例。
  `pytest -m smoke` 只收集 5 条，那条造数据的用例根本没被选中，一跑就红。
  需要公共数据就声明 `existing_product` 这类 fixture——写在参数里，pytest 保证先建好。
- **回归必须重试，冒烟不重试**：回归连公网，超时/限流/5xx 是常态（`--reruns 2 --reruns-delay 1`
  只治外部抖动，断言失败重试也白搭）；冒烟只跑主干，它红了就是真红了，重试只会掩盖问题。
- **回归也必须起 mock**：CI 上先 `python mock/app.py &` 并轮询 `/products` 直到 200，
  再跑 `--env=mock` 全量。没有真实服务，59 条会全变成 `ConnectionError`。
- 失败也上传报告：`if: always()` 保证 artifact 里能看到挂在哪一条。
- Python 版本跟本地 `.venv` 对齐（3.13），避免"本地绿、CI 红"这种最难查的问题。

## 目录说明

```
api_auto/
├─ config/
│  ├─ config.yaml      # environments：dev / test / mock 三套环境（地址、超时、账号、db_path）
│  └─ settings.py      # Config 对象：读 yaml + 按 --env 切换环境
├─ common/
│  ├─ client.py        # HttpClient：requests.Session 封装（拼地址、超时、日志、渲染占位符）
│  ├─ context.py       # 变量池：存/取变量，把 ${token} 换成真实值
│  ├─ functions.py     # 热加载函数：yaml 里写 ${gen_phone()} 时现调现算
│  ├─ sign.py          # 签名工具：参数排序 + 拼密钥 + md5（有独立单元测试）
│  ├─ extractor.py     # extract：按 jsonpath 规则把响应里的值存进变量池
│  ├─ runner.py        # 通用用例执行器：一份 yaml 数据 → 一次完整调用
│  ├─ asserter.py      # 统一断言：相等 / contains / not_empty / gt / lt / type / length / regex / 整体断言 / 数据库 / schema
│  ├─ db.py            # 数据库直连：query_one / execute（绕过接口查库，通道 B）
│  ├─ yaml_util.py     # 读 data/ 下的用例数据
│  ├─ json_util.py     # jsonpath 取值工具
│  └─ logger.py        # 日志（logs/api.log）
├─ schemas/            # 结构契约：product.json（单条）/ product_list.json（列表）
├─ data/               # 用例数据（yaml）
├─ testcases/          # 用例
├─ mock/               # 本地 mock 服务：Flask + SQLite，给数据库校验提供可碰库的被测对象
│  └─ app.py           # /auth/login、GET|POST /products、DELETE /products/<id>、/reset
├─ .github/workflows/  # GitHub Actions：smoke.yml(每次 push) + api-test.yml(每天定时全量)
├─ docs/               # 学习指南、练习说明
├─ conftest.py         # fixture：ctx / client / token / auth_client + --env 参数
├─ run.py              # 一键跑：清结果 → pytest → allure generate
├─ pytest.ini
└─ requirements.txt
```

## 五个 fixture 的区别（conftest.py）

| fixture | 作用域 | 用途 |
|---|---|---|
| `ctx` | session | 变量池，配合 extract 与 `${}` 占位符使用 |
| `init_context` | session（autouse） | 自动把登录 token 放进变量池，yaml 里可直接写 `${token}` |
| `cleanup_test_data` | session（autouse） | 收尾统一删除本轮创建的数据 |
| `client` | session | 未登录的客户端，查公开接口用 |
| `token` | session | 只登录一次，所有用例共用 |
| `auth_client` | function | 带 `Authorization` 头的客户端（改造后暂无用例使用，保留演示 `remove_header` 的坑） |

用例里要哪个就把名字写进参数，pytest 自动注入 —— 不用手动创建。
（`autouse=True` 的两个不用写名字，自动生效。）

## yaml 用例字段速查

所有 `data/*.yaml` 结构完全一致，加场景只改这里：

```yaml
- case: 用例名                      # 显示在 pytest 输出和报告里
  story: 报告里的二级分组
  request:
    method: GET
    path: /products/${product_id}   # 支持 ${} 占位符
    params: {limit: 1}
    json: {title: "auto-${random_str(8)}"}
    headers: {Authorization: "Bearer ${token}"}
  expect_status: 200                # 也可写 [400, 404] 多个都算对
  schema: product                   # 可选：整份响应必须符合 schemas/product.json 的结构契约
  extract: {product_id: $.id}       # 取响应里的值存进变量池
  expect:
    $.email: john@mail.com          # ① 相等
    $.price: {gt: 0}                # ② 高级：contains / not_empty / gt / lt / type / length / regex
    $.title: {type: str}            # ② 高级：断言类型（值必须是 str 类型）
    $.images: {length: 1}           # ② 高级：断言长度（列表个数 / 字符串字符数）
    $.title: {regex: "^auto-"}      # ② 高级：断言能匹配正则
    "@length": 1                    # ③ 对整份响应断言（@ 必须加引号）
  cleanup:                          # 兜底清理，测试结束统一执行
    method: DELETE
    path: /products/${product_id}
    headers: {Authorization: "Bearer ${token}"}
  db_assert:                        # 可选：数据库断言（需环境配了 db_path）
    sql: SELECT name, price FROM products WHERE id = ${product_id}
    expect: [小米15, 4999]           # 按列顺序比对；写 null 表示期望查不到
  sign: {secret: my_secret}         # 可选：自动算签名
```

## 接口关联：extract + 占位符

yaml 里声明"提取什么"，后面用例用 `${变量名}` 引用，发送前自动替换：

```yaml
extract:
  token: $.access_token        # 从登录响应里取出 token 存进变量池
  product_id: $.id             # 从创建响应里取出商品 id
```

```yaml
path: /products/${product_id}                 # 路径里引用
headers: {Authorization: "Bearer ${token}"}   # 请求头里引用
```

执行一条用例的固定 7 步（见 `common/runner.py`）：
`渲染占位符 → 发请求 → 断言状态码 → extract 提取 → 断言 schema → 断言 expect 字段 → 断言数据库`。
schema 放在 expect 之前是有意的：结构错了，逐字段断言报出来的错会指向错误的排查方向。
所以 `testcases/test_extract.py` 里几乎没有代码 —— **加场景只改 yaml**。

### 热加载函数

yaml 里写函数调用，执行到那一刻才现算，解决"数据每次跑必须不一样"：

```yaml
title: "auto-${random_str(8)}"     # 随机标题，避免重复
phone: "${gen_phone()}"            # 随机手机号
order_no: "${timestamp()}"         # 时间戳
```

可用函数见 `common/functions.py`；**只能调用该模块里定义的函数**（`context.py` 做了限制）。

### 测试数据自动清理

用例加 `cleanup` 字段，框架登记下来，全部跑完后统一删除：

```yaml
  cleanup:
    method: DELETE
    path: /products/${product_id}
    headers: {Authorization: "Bearer ${token}"}
```

登记发生在 expect 断言**之前**，所以中间断言失败也会清干净（见 `conftest.py::cleanup_test_data`）。

## 结构契约校验：接口断言管不到的"形状"

`expect` 是**抽查几个字段**，`schema` 是**检查整份响应的形状**。三种拦法的覆盖面对比：

| 写法 | 管什么 | 后端把 `price` 从 `99` 改成 `"99"` | 后端删掉 `id` 字段 |
|---|---|---|---|
| `$.price: 99` | 这一个值 | 红 | **绿（没测到）** |
| `$.price: {type: int}` | 这一个字段的类型 | 红 | **绿（没测到）** |
| `schema: product` | 整份结构 | 红 | 红 |

所以 schema 的价值不是"比 expect 更强"，而是**省事**：一份 7 行的 json 保护 20 个字段，不用一个个写 expect。

### 怎么写

`schemas/product.json`（单条商品）：

```json
{
    "type": "object",
    "required": ["id", "title", "price"],
    "properties": {
        "id": {"type": "integer"},
        "title": {"type": "string"},
        "price": {"type": "number"}
    }
}
```

`schemas/product_list.json`（列表，把单条规则套进 `items`）：

```json
{
    "type": "array",
    "items": {
        "type": "object",
        "required": ["id", "title", "price"],
        "properties": {"id": {"type": "integer"}, "title": {"type": "string"}, "price": {"type": "number"}}
    }
}
```

核心规则：**schema 的结构必须跟数据的结构长成一样**。数据是数组，顶层就是 `type: array`；
"每个元素都要有 id"这句话必须写在 `items` 里面，因为 `items` 才是"对每个元素应用一次"的开关。

### 三个静默失效（全都变成假绿）

这三个都是亲手撞过的：

| 写法 | 结果 | 原因 |
|---|---|---|
| `"require"` 少个 d | 绿 | 关键字不认识，当没写 |
| `required` 写在数组层（不套 `items`） | 绿 | 该关键字只对 object 生效，对数组跳过 |
| 只写 `properties` 不写 `required` | 绿 | 字段缺失时无值可查，什么都不管 |

**共同原因：jsonschema 遇到"管不了"的情况一律跳过，从不主动报错。**
`check_schema()`（检查 schema 自身是否合法）也抓不到拼写错误，因为 JSON Schema 规范允许自定义关键字。

所以铁律：**schema 写完，必须拿一份故意违规的数据跑一次，它必须红。红不了就是在空转。**

### 另外几个坑

- `case.get("schema")` 必须用 `get`：59 条里只有 4 条挂 schema，用方括号会让其余 55 条全 `KeyError`
- schema 放在 expect **之前**：结构错了，`$.category.name` 取不到会报"不应为空"，把你引去查业务逻辑，
  实际是结构变了 —— 前一道门是后一道门的前提（跟 `assert_db` 里"先确认查得到再比对"同一个道理）
- 空数组 `[]` 永远通过 `items` 校验（应用 0 次）。拦"列表莫名其妙返回空"要靠 `@not_empty`，schema 管不了
- `raise ... from e` 的 `from e` 不能省：它保留 jsonschema 的 `Failed validating` 和 `On instance` 原文
- 用 `raise AssertionError` 而不是 `assert False`：`assert` 在 `python -O` 下会被整个删掉

## 数据库校验：接口断言 + 数据库断言双通道

### 为什么需要它

接口说"创建成功了"**不等于**数据真的存进去了。实测过一次：把服务端的 `conn.commit()`
注释掉，接口照样返回 `201` 并给了一个 id，但数据库里一条记录都没有 ——
**接口断言全部通过，数据库断言一查就红。**

> 接口断言 = 听服务员说"菜做好了"；数据库断言 = 亲自去厨房看盘子。

练手站 escuelajs 的数据库在人家服务器上，碰不到，所以做不了这层校验。
解决办法是**自建一个 mock 服务**（`mock/app.py`，Flask + SQLite），让被测对象变成白盒：
HTTP 调接口（通道 A）+ sqlite3 直连查库（通道 B）两条路都有。

### 跑起来

```bash
python mock/app.py                           # 终端 1：保持运行，看到 Running on http://127.0.0.1:5000
pytest testcases/test_db.py --env=mock -v    # 终端 2
```

| 用例 | 接口断言 | 数据库断言 |
|---|---|---|
| 创建商品后数据库里应有该记录 | 201 | `SELECT ... WHERE id=1` → `['小米15', 4999.0, 30]` |
| 删除商品后数据库里应查不到 | 200 | 同一条 SQL → 查不到（`expect: null`） |
| 删除不存在的商品应返回 404 | 404 | `WHERE id=99999` → 查不到 |

三条用例顺序依赖：第一条 `extract` 出 `product_id`，第二条、第三条引用它。

### yaml 怎么写

```yaml
- case: 创建商品后数据库里应有该记录
  request:
    method: POST
    path: /products
    json: {name: 小米15, price: 4999, stock: 30}
  expect_status: 201
  extract:
    product_id: $.id                     # 存进变量池，后面用例用
  expect:
    $.name: 小米15                        # 通道 A：验响应
  db_assert:                             # 通道 B：验数据库
    sql: SELECT name, price, stock FROM products WHERE id = ${product_id}
    expect: [小米15, 4999, 30]            # 按 SELECT 的列顺序比对
    # expect: null                        # 写 null 表示"期望这一行查不到"
```

要点：

- `sql` 会先过 `ctx.render()`，`${product_id}` 才换成真实 id
- `expect` 是列表，和查询结果的元组**按列顺序**比对（`SELECT` 出来是元组，没有字段名）
- `expect: null` → Python 读到 `None` → 断言 `fetchone() is None`，正合"删除后应该查不到"
- 没配 `db_path` 的环境（dev / test）**自动跳过并记一条 warning**，老用例不受影响

### 踩过的坑

| 现象 | 原因 |
|---|---|
| `database is locked` / `unable to open database file` | 同时开了多个 mock 服务进程抢同一个 `shop.db`，只留一个 |
| 请求打到 escuelajs 公网、POST /products 返回 500 | 忘了加 `--env=mock`（看日志第一行"环境 = ?"） |
| `405 Method Not Allowed` | 路径对但方法没注册（`/products/<int:pid>` 只登记了 DELETE） |
| 数据库断言不执行、日志一条没有 | 环境没配 `db_path`，属预期行为（向后兼容设计） |
| teardown 出现 `DELETE /products/1 -> 404` | 第一条的 `cleanup` 重复删已被第二条删掉的数据，**保留**它更稳妥（单独跑第一条时不脏库） |

`mock/shop.db` 是运行生成的，已加进 `.gitignore`，不进仓库。

## 练习站点的已知"坑"（都是实测出来的）

- `GET /products?limit=1` **必须同时传 offset**才生效，否则返回全部数据
- `PUT /products/{id}`（更新）目前返回 **500**，接口本身有问题 —— 所以用例里没写更新场景
- 查询不存在的商品返回 **400**（正常应该是 404），测试用例里按 `in (400, 404)` 断言
- 创建商品必须带 token，不带会返回 400
- **公共数据会被别人删**：`GET /products/1` 这类写死 id 的用例随时可能变 400，
  正确做法是先查列表拿一个真实存在的 id 再用（见 `testcases/test_product.py::test_detail`）
- 请求头里**不能写中文**（会报 `UnicodeEncodeError`）

这些"坑"本身就是接口测试的价值所在：文档写的和实际的往往不一样。
