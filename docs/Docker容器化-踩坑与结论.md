# Docker 容器化：做了什么、踩了什么、为什么停下

> 时间：2026-12-12
> 产物：`Dockerfile`、`mock/requirements.txt`、`docker-compose.yml`
> 结论：**容器化定位为「部署能力验证」，日常测试仍在宿主机跑。**

---

## 一、做了什么

```
python:3.13-slim 基础镜像
  → 只装 flask + waitress（不装 pytest/locust 那 10 个测试依赖）
  → COPY mock/app.py
  → EXPOSE 5000
  → CMD ["python", "app.py"]
```

| 文件 | 作用 |
|---|---|
| `Dockerfile` | 构建镜像 |
| `mock/requirements.txt` | 容器专用依赖（2 行），与根目录全量依赖分开 |
| `docker-compose.yml` | 一条命令起服务，路径用相对 `./mock` |

**为什么单独一份 requirements**：测试工具不该进服务镜像。`pytest`、`locust`、`allure` 装进去只会让镜像变大、构建变慢。

**为什么先 COPY 依赖再 COPY 代码**：Docker 按层缓存。依赖很少改、代码经常改，顺序反了会导致每次改代码都重装依赖。

---

## 二、踩了三个坑

### 坑 1：`127.0.0.1` 在容器里指的是容器自己

**现象**：容器内的服务能访问，宿主机 `curl` 不通。

**原因**：`serve(app, host="127.0.0.1")` 只监听容器内部的回环地址。Docker 的 `-p 5000:5000` 把宿主机的请求转到**容器的网卡地址**（如 `172.17.0.2`），不是 `127.0.0.1`，所以请求到不了。

**修法**：`host="0.0.0.0"`（监听所有网卡）。

**两道门要分清**：

| 门 | 管什么 | 对应参数 |
|---|---|---|
| 门 1 | 请求能不能从宿主机进到容器 | `-p 5000:5000` |
| 门 2 | 容器里的服务收不收这个请求 | `host` 监听地址 |

**两个都得对，链路才通。**

### 坑 2：PowerShell 里 `curl` 不是 curl

**现象**：报「基础连接已经关闭」或「The browser sent a request that this server could not understand」。

**原因**：PowerShell 里 `curl` 是 `Invoke-WebRequest` 的别名，不是 curl 程序。它对空数组响应和带引号的 JSON 参数处理都有问题。

**修法**：写 `curl.exe`（带 `.exe`）强制调用真 curl。

**另外**：PowerShell 5.1 传给原生程序的参数里，双引号会被吞掉。所以 JSON 要用**单引号**包：

```powershell
curl.exe -X POST http://127.0.0.1:5000/products -H "Content-Type: application/json" -d '{"name":"x","price":1}'
```

### 坑 3（核心）：WAL 模式不能跨 Windows/Linux 共享同一个库

**现象**：
- 容器跑起来，数据库写不进去，`500 Internal Server Error`
- 容器日志：`sqlite3.OperationalError: unable to open database file`
- 同样的文件，宿主机能打开，容器报打不开

**排查过程**：

```
1. 宿主机 ls 看到 shop.db 存在、8192 字节
2. 容器内 open(p,"rb") 能读 16 字节 —— 文件没坏
3. 复制一份就能打开 —— 内容也没坏
4. 交替访问 10 轮：宿主机每次都 OK，容器每次都 FAIL
   → 规律出来了：宿主机一访问，容器就废
```

**根因**：

SQLite 的 WAL 模式靠两个辅助文件做并发控制：

```
shop.db-wal   写前日志
shop.db-shm   共享内存索引  ← 关键
```

`-shm` 是 **mmap 共享内存文件**，依赖操作系统的内存映射机制同步。

- 宿主机是 **Windows**（Windows 内存映射）
- 容器是 **Linux**（Linux 内存映射）

**两个系统对同一个 `-shm` 的理解不一致**，容器看到锁状态无效，直接拒绝打开。

**这不是 Docker 的 bug，是 WAL 的设计前提被破坏**——它假设所有访问者共享同一套内存映射。

**还踩过一个衍生坑**：删掉宿主机上的 `shop.db` 后，容器里仍然报 `unable to open database file`。原因是 **Docker Desktop 的绑定挂载有 dentry 缓存**，必须 `docker restart` 才刷新。

---

## 三、最终结论：为什么选「路 1」

发现 WAL 不兼容后，有两条路：

| 方案 | 做法 | 取舍 |
|---|---|---|
| **路 1（选了这个）** | 容器只做部署验证，日常测试本地跑 | 简单，但没实现"环境完全统一" |
| 路 2 | pytest 也进容器，两容器共享 Docker 卷 | 彻底，但要重构测试架构，工作量大 |

**选路 1 的理由**：

> 这个项目的核心价值是「框架设计 + 缺陷发现 + 性能归因」，Docker 是加分项。
> 为了 Docker 重构整个测试架构，投入产出比不划算。

**两套环境二选一，永远不同时开**：

| 场景 | 命令 |
|---|---|
| **日常跑用例** | `docker compose down` → 本地 `python mock\app.py` → `pytest --env=mock`（**67 passed**） |
| **验证容器化** | 本地服务停掉 → `docker compose up -d` → `curl.exe` 验证 → `docker compose down` |

**不同时开的两个原因**：

1. 都占 5000 端口，第二个起不来
2. 宿主机和容器同时访问 `shop.db`，`-shm` 跨系统不一致 → 容器崩

---

## 四、面试怎么讲（可直接用）

> 我把 mock 服务容器化了，但发现一个不兼容：本地跑用例全绿，容器一起跑，数据库断言就挂。
>
> 查出来是 WAL 模式的问题。它靠 `-shm` 这个共享内存文件做并发控制，而 Windows 宿主机和 Linux 容器的内存映射机制不一致，同一个库被两边同时访问就会报 `unable to open database file`。
>
> 我判断这是 WAL 的设计前提被破坏，不是配置能解决的。所以把容器化定位成「部署能力验证」，日常测试还是本地跑——**先保证测试有效，再谈环境统一**。

**这段话的价值**：不是「我会 Docker」，而是「我能查到跨系统问题的根因，并且能做出取舍」。

---

## 五、`docker compose` 常用命令

| 操作 | 命令 |
|---|---|
| 起 | `docker compose up -d` |
| 停并删容器 | `docker compose down` |
| 看状态 | `docker compose ps` |
| 看日志 | `docker compose logs -f mock` |
| 进容器 | `docker compose exec mock bash` |
| 校验配置 | `docker compose config` |

**注意**：`exec` 后面跟**服务名**（`mock`），不是容器名（`api-mock`）。

---

## 六、YAML 的三个雷

```yaml
services:
  mock:                # 缩进 2 空格 = 属于 services
    build: .           # 缩进 4 空格 = 属于 mock
    ports:
      - "5000:5000"    # 缩进 6 空格 = 属于 ports
    volumes:
      - "./mock:/app"
```

1. **缩进就是层级**——全顶格写，YAML 认为它们是三个平级的东西
2. **引号必须成对**——`- "./mock:/app` 少一个 `"`，报错信息很难懂
3. **`- ` 缩进统一两格**——合法但容易和别的 key 混淆

**路径用 `./mock` 不用绝对路径**——换机器、上 CI 都能跑。

---

## 七、自测 12 题（含答案）

### 基础层

**Q1. Dockerfile 为什么用 `python:3.13-slim`，不用 `python:3.13`？**

`slim` 是精简版，砍掉了 gcc 等编译工具链，体积从约 1GB 降到 150MB 左右。我们的依赖是纯 Python 包（flask/waitress），不需要编译环境。
`3.13` 是为了和本地 `.venv` 一致——11-04 踩过「CI 用 3.11 跑 3.13 代码触发 PEP 701 语法错」的坑。

**Q2. `EXPOSE 5000` 到底做了什么？**

**什么也没做**，只是写给读 Dockerfile 的人看的声明。真正让宿主机访问到的是 `docker run -p 5000:5000`。删掉 `EXPOSE` 也能跑。

**Q3. 为什么单独建 `mock/requirements.txt` 只放两行？**

测试依赖不该进服务镜像。

| 装全部 12 个包 | 只装 2 个 |
|---|---|
| 镜像大几百 MB | 约 150MB |
| 构建慢（要装 pytest/locust） | 快 |
| 攻击面大 | 小 |

**原则**：镜像里只放「运行时必需的」。

**Q4. 为什么先 `COPY requirements.txt` 再 `COPY app.py`？反过来会怎样？**

**层缓存**。Docker 按指令逐层构建，某一层的输入没变就复用缓存。

```
依赖很少改（一个月一次）
代码经常改（一天十次）
```

顺序对了：改代码时 `pip install` 那层命中缓存，几秒完成。
顺序反了：每次改代码都要重新 `pip install`，几十秒到几分钟。

### 核心层（实际踩的坑）

**Q5. 容器里的 `127.0.0.1` 指的是谁？为什么本地跑不用改 host？**

容器里的 `127.0.0.1` 指**容器自己**，不是 Windows 宿主机。
本地跑时 pytest 和 mock 在同一台机器、同一个回环地址上，请求一发就到。容器里，请求是从宿主机经 Docker 转发到**容器网卡**（`172.17.0.2`）进来的，回环地址收不到。

**Q6. `-p 5000:5000` 和 `host="0.0.0.0"` 分别解决什么？**

**两道门**：

| 门 | 解决什么 | 参数 |
|---|---|---|
| 门 1 | 请求能不能从宿主机**进到**容器 | `-p 5000:5000` |
| 门 2 | 容器里的服务**收不收**这个请求 | `host` 监听地址 |

`127.0.0.1` = 只开内门；`0.0.0.0` = 所有门都开。**两道都开，链路才通。**

**Q7. 卷挂载只挂 `shop.db` 单个文件，会有什么后果？**

宿主机查不到新数据。
WAL 模式下新写入先进 `shop.db-wal`，主库还没更新。只挂 `shop.db` 一个文件，`-wal` 和 `-shm` 留在容器里，宿主机读主库读到的是旧数据。
**修法**：挂整个目录 `./mock:/app`。

**Q8（最重要）. 为什么宿主机和容器同时访问同一个 `shop.db` 会崩？**

`-shm` 是 **mmap 共享内存文件**，WAL 靠它做并发控制。

```
Windows 宿主机 → Windows 的内存映射机制
Linux 容器     → Linux 的内存映射机制
        ↓
同一个 -shm，两套理解不一致
        ↓
容器判定「锁状态无效」→ sqlite3.OperationalError: unable to open database file
```

**这不是 Docker 的 bug，是 WAL 的设计前提被破坏**——它假设所有访问者共享同一套内存映射。
**验证方式**：交替访问 10 轮，宿主机 10/10 成功，容器 10/10 失败，规律明确。

### 深度层

**Q9. 为什么 compose 里写 `./mock` 而不是绝对路径？**

**可移植**。绝对路径 `C:/Users/A/...` 只在你这台机器有效，换机器、上 GitHub Actions 全部失效。
`./mock` 相对于 compose 文件所在目录，到哪都对。

**Q10. 什么情况下才值得把测试也容器化？**

**被测系统有多依赖时。**

| 场景 | 值得吗 |
|---|---|
| 要 MySQL + Redis + Kafka | **值得**，手装是噩梦 |
| 团队 10 人环境各不相同 | 值得 |
| 本项目的 mock（只有 SQLite） | **不值得** |

零依赖服务的容器化收益极低，半天工作量只换来「换个方式跑」。

**Q11. 如果 Dockerfile.test 的 CMD 写成 `python app.py & pytest --env=mock`，有什么问题？**

三个问题：

1. **服务没起来就开始测**：`&` 只是丢到后台，pytest 立刻发请求 → 连接被拒
2. **PID 1 是 pytest**：它一退出容器就停，后台的 app.py 被强杀
3. **退出码可能传不出来**：不是 pytest 的退出码作为容器退出码，CI 永远绿（假绿）

**Q12. 怎么判断容器里的 mock「起来了」？为什么不能 `sleep 3`？**

**轮询**：

```sh
until curl -s http://127.0.0.1:5000/products > /dev/null; do sleep 0.2; done
```

**为什么不 sleep**：

- 慢机器上 3 秒不够 → 偶发失败
- 快机器上白等 3 秒
- 这是 flaky 测试的经典来源

项目规范就是零 sleep——UI 项目用显式等待，这里用轮询，同一个道理。

### 掌握情况

| 层级 | 状态 |
|---|---|
| 基础（Q1-4） | 能讲 |
| 核心（Q5-8） | **能讲，且比一般人深**（Q8 是硬收获） |
| 深度（Q9-12） | Q9 能讲；Q11、Q12 原理懂、未实操 |

**面试能扛住：Q5、Q6、Q7、Q8、Q10。** 这五题足够撑起 Docker 这一栏。
