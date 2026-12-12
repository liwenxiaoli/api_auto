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
