# MySQL 第二课：事务与隔离级别（2026-12-20）

> 目标：用两个 `mysql>` 会话窗口，把 **ACID / 行锁 / 脏读 / 不可重复读 / 幻读**
> 从名词变成亲眼看到的现象（100→50→60、20.74 秒、count 2→3）。
> 准备：`docker start mysql-lab` → 开两个 PowerShell 窗口，各执行
> `docker exec -it mysql-lab mysql -uroot -proot lab`（A=写，B=读）。
> 注意：Windows 终端里中文可能传不进客户端（名字变空），本课名字用拼音即可。

## 0. 准备表

```sql
DROP TABLE IF EXISTS accounts;
CREATE TABLE accounts (id INT PRIMARY KEY, name VARCHAR(20), balance INT);
INSERT INTO accounts VALUES (1, 'zhangsan', 100), (2, 'lisi', 200);
SELECT @@transaction_isolation, @@autocommit;   -- REPEATABLE-READ | 1
```

- `autocommit=1`：每条语句自己就是一个事务、执行完立即提交 → 想“整批做、可撤”必须 `BEGIN`。
- `READ UNCOMMITTED` / `READ COMMITTED` / `REPEATABLE READ`（MySQL 默认） / `SERIALIZABLE`；
  切会话级隔离：`SET SESSION TRANSACTION ISOLATION LEVEL xxx;`（只影响当前窗口）。

## 1. 实验 1：未提交的修改，别的会话看不见；ROLLBACK 能撤销

| 步 | 窗口 | SQL | 看到 |
|---|---|---|---|
| ① | A | `BEGIN; UPDATE accounts SET balance = balance - 50 WHERE id = 1;` | A 查 `id=1` → **50**（自己改的自己看得见） |
| ② | B | `SELECT * FROM accounts WHERE id = 1;` | **100**（A 未提交，B 看不到；而且这句不等锁） |
| ③ | A | `ROLLBACK;` | A 再查 → **100**（撤销，像没发生） |

- 对应 ACID：② 是**隔离性**（未提交对外不可见）；③ 是**原子性**（-50 整条撤销）。

## 2. 实验 2：行锁 —— 改同一行要排队

| 步 | 窗口 | SQL | 看到 |
|---|---|---|---|
| ① | A | `BEGIN; UPDATE accounts SET balance = balance - 50 WHERE id = 1;` | A 查到 **50**（不提交） |
| ② | B | `UPDATE accounts SET balance = balance + 10 WHERE id = 1;` | 光标停住、**耗时 20.74 秒**才 `Query OK`（等 A 的锁） |
| ③ | A | `COMMIT;` | B 立刻返回 |
| ④ | A/B | `SELECT * FROM accounts WHERE id = 1;` | 两边都是 **60** |

- `UPDATE` 是**当前读**：B 解锁后读到最新已提交的 50，再 +10 = **60**，不是按旧快照 100 +10 = 110。
- 行锁（X 锁）由 A 的 `UPDATE` 加上，**一直持有到 COMMIT / ROLLBACK**（或断开连接）。
- 等锁上限：`innodb_lock_wait_timeout` 默认 **50 秒** → 超时报 `ERROR 1205 (HY000): Lock wait timeout exceeded`；死锁是 `ERROR 1213`。
- 锁是行级不是表级：B 改 `id=2` 不会卡。

## 3. 实验 3：四种“读”的现象（B 为读方、A 为写方）

| 隔离级别（B 会话设置） | B 第 1 次读 | A 的动作 | B 第 2 次读 | A 的动作 | B 第 3 次读 | 现象 |
|---|---|---|---|---|---|---|
| `READ UNCOMMITTED` | 100 | BEGIN; UPDATE 50（不提交） | **50** | ROLLBACK | **100** | **脏读**：读到从未提交、随后消失的 50 |
| `READ COMMITTED` | 100 | BEGIN; UPDATE 50; COMMIT | **50** | — | — | **不可重复读**：同一事务两次读同一行值变了 |
| `READ COMMITTED` | `COUNT(*) WHERE balance>50` = **2** | BEGIN; INSERT (3,'wangwu',300); COMMIT | **3** | — | — | **幻读**：同一事务两次范围查询多出一行 |
| `REPEATABLE READ`（默认） | balance=100；count=3 | BEGIN; UPDATE id1=50; INSERT (4,'zhaoliu',400); COMMIT | balance=**100**；count=**3** | B COMMIT 后再查 | **50**；3 | 事务内三现象都不出现；结束事务后的新读才见新数据 |

- RR 那行 count 前后都是 3 是巧合：快照里是 `id1=100,id2=200,id3=300`；提交后真实是 `id1=50,id2=200,id3=300,id4=400` —— id1 掉出条件、id4 新进入，抵消。看 balance 100→50 更直观。
- 实验跑法用 Python 驱动两个 `docker exec -i mysql-lab mysql --unbuffered --table lab` 子进程（每个子进程=一个独立连接），自动按 A/B 交替发送语句；等价于开两个窗口手敲。

## 4. 原理（只需讲到这个粒度）

- **快照读**（普通 `SELECT`）：MVCC，第一次快照读生成 read view；之后按 undo 日志拼出“这个视图可见的旧版本”——不加锁、不等人，所以实验 1 里 B 不等就返回 100；也是 RR 下同一事务两次读一样的来源。
- **当前读**（`UPDATE / DELETE / INSERT` 检查、`SELECT ... FOR UPDATE`）：读**最新已提交**版本并加行锁/间隙锁——所以实验 2 里 B 排队 20.74 秒，解锁后拿到 50 再 +10 = 60。
- **RR 下的幻读**：快照读靠 MVCC 不幻读；当前读靠 next-key lock（行锁+间隙锁）挡住范围内插入；但“先快照读、再当前读 UPDATE 范围”仍可能改到别人新插的行 —— 标准定义 RR 允许幻读，InnoDB 只是用 next-key lock 补了大部分。
- 隔离级别对照：

| 隔离级别 | 脏读 | 不可重复读 | 幻读 |
|---|---|---|---|
| READ UNCOMMITTED | 可能 | 可能 | 可能 |
| READ COMMITTED（Oracle/PostgreSQL 默认） | 不会 | 可能 | 可能 |
| REPEATABLE READ（MySQL 默认） | 不会 | 不会 | InnoDB 普通读不会 |
| SERIALIZABLE | 不会 | 不会 | 不会（读也加锁，最慢） |

- 不需要读 MySQL 源码；实际排查用：`information_schema.INNODB_TRX`、`performance_schema.data_locks` / `data_lock_waits`。

## 5. 和测试工作的关系

- 写测试注意事务边界：不 `COMMIT` 别的连接/用例读不到；事务不结束会**一直占锁**，别的用例 UPDATE 卡死（就是那 20.74 秒）；用例结束必须 commit/rollback 并关连接 → 对应项目 conftest 的 cleanup + `/reset` 兜底。
- 并发一致性用例怎么设计：多线程/多连接同时扣同一账户；断言总账守恒、余额/库存不为负、成功次数=允许数量、失败返回 409/400 或 `1205/1213`、同一单号**幂等**；异常注入中途失败后两边余额回初始（原子性）。
- 面试两问：“介绍一下索引”（第一课：B+ 树、EXPLAIN、失效场景）、“介绍一下事务和隔离级别”（本课：RR 默认、三种读异常、快照读 vs 当前读、行锁、1205/1213），都能配自己实测的数字说。

## 6. 自测 10 题（题目 + 完整答案）

> 每题都带题目原文与完整答案；用户作答后的得分与订正追加在 6.11。

### 6.1
**题目**：ACID 四个字母各指什么？对应实验 1/2 里哪个具体现象或操作？

**答案**：
- **A 原子性**（Atomicity）：事务内操作要么全生效、要么全不生效 → 实验 1 的 `ROLLBACK` 把 -50 撤销回 100。
- **C 一致性**（Consistency）：事务前后数据都满足约束（转账总额守恒、余额不为负）→ 实验 2 结束两边都是 60，没有变成 110 这种错账。
- **I 隔离性**（Isolation）：并发事务互不干扰 → 实验 1 里 B 看不到 A 未提交的 50（读到 100）；实验 2 里 B 的 UPDATE 要排队等 A 的行锁。
- **D 持久性**（Durability）：`COMMIT` 后数据落盘（redo log），之后另开会话仍能看到新值。

### 6.2
**题目**：`autocommit=1` 时为什么还必须写 `BEGIN`？不写 `BEGIN` 直接 `UPDATE` 会怎样？

**答案**：`autocommit=1` 的含义是“每条语句自己就是一个事务，执行完立即提交”。不写 `BEGIN` 直接 `UPDATE`，50 会立刻提交，之后的 `ROLLBACK` 什么也撤不回。`BEGIN` 的作用是把自动提交挂起，让后面多条语句算作一批，直到 `COMMIT` 或 `ROLLBACK` 才结束。

### 6.3
**题目**：实验 1 里 B 的 `SELECT` 为什么没等锁、直接返回 100？这叫什么读？

**答案**：普通 `SELECT` 是**快照读**（MVCC）：不加锁，不读 A 正在改的那份新数据，而是按 undo 日志拼出已提交的旧版本（100），所以不等行锁。

### 6.4
**题目**：实验 2 里 B 的 `UPDATE` 为什么卡了 20.74 秒？在等什么？谁放的锁？A 一直不提交会怎样（报错/超时值）？

**答案**：`UPDATE` 是**当前读**，必须先拿到 `id=1` 那一行的**行写锁（X 锁）**；锁由 A 之前那条 `UPDATE` 加上、一直持有到 A 的事务结束（`COMMIT` / `ROLLBACK` / 连接断开）。B 实测等 20.74 秒就是在等 A 释放锁。A 一直不提交：等满 `innodb_lock_wait_timeout`（默认 **50 秒**）后 B 报 **`ERROR 1205 (HY000): Lock wait timeout exceeded`**；两个事务互相等对方的锁则是死锁 **`ERROR 1213`**。

### 6.5
**题目**：B 解锁后为什么最后是 60 而不是 110？“当前读”和“快照读”的区别是什么？

**答案**：B 的 `UPDATE` 是当前读，读的是**最新已提交**的值：A 已把 100 改成 50 并提交 → B 读到 50，再 +10 = **60**（若按旧快照 100+10 就会是 110，那是丢更新）。

|  | 快照读 | 当前读 |
|---|---|---|
| 语句 | 普通 `SELECT` | `UPDATE / DELETE / INSERT` 检查、`SELECT ... FOR UPDATE` |
| 读哪一版 | 事务开始/首次读时的旧版本（undo 拼出） | 最新已提交版本 |
| 加锁 | 不加 | 加行锁 / 间隙锁 |

### 6.6
**题目**：脏读、不可重复读、幻读各自什么现象？各用一句实验步骤说明。

**答案**：
- **脏读**：读到别人未提交、之后回滚掉的数据 → RU 下 A 改 50 未提交，B 读到 50；A `ROLLBACK` 后变回 100。
- **不可重复读**：同一事务内两次读**同一行**值不同 → RC 下 B 先读 100，A 改 50 提交，B 再读变成 50。
- **幻读**：同一事务内两次**范围查询**行集变化 → RC 下 B 先 `COUNT(*) WHERE balance>50` = 2，A INSERT 300 提交，B 再数 = 3。

### 6.7
**题目**：四种隔离级别各防哪些现象？MySQL 默认哪个？Oracle/PostgreSQL 默认哪个？

**答案**：

| 隔离级别 | 脏读 | 不可重复读 | 幻读 |
|---|---|---|---|
| READ UNCOMMITTED | 可能 | 可能 | 可能 |
| READ COMMITTED | 不会 | 可能 | 可能 |
| REPEATABLE READ | 不会 | 不会 | InnoDB 普通读不会 |
| SERIALIZABLE | 不会 | 不会 | 不会（读也加锁，最慢） |

MySQL 默认 **REPEATABLE READ**；Oracle / PostgreSQL 默认 **READ COMMITTED**。

### 6.8
**题目**：InnoDB 的 RR 是怎么让“同一事务两次读一样”的？（read view / undo 一句话）

**答案**：靠 **MVCC**：事务第一次快照读时生成 read view（记录当时哪些事务还活跃），之后普通 `SELECT` 沿 undo 版本链找“这个视图可见的旧版本”，别人后来提交的新值它看不见——不是靠把整张表锁住。

### 6.9
**题目**：RR 下 `SELECT` 和 `UPDATE ... WHERE` 读到的数据版本一样吗？为什么？由此回答“RR 还有没有幻读”。

**答案**：不一样：`SELECT` 是快照读（旧版本），`UPDATE` 是当前读（最新已提交 + 加锁）。标准定义的 RR 允许幻读，InnoDB 用 next-key lock（行锁 + 间隙锁）挡住了大部分插入幻读，但“先快照读没看到、再当前读 UPDATE 范围却改到别人新插的行”这种混用场景仍可能出现。面试标准答法：*RR 下快照读靠 MVCC 不幻读；当前读靠 next-key 锁防插入；严格来讲 RR 并不完全杜绝幻读。*

### 6.10
**题目**：测试角度：测“并发扣款/扣库存”这类场景，你会怎么设计断言？至少说两点。

**答案**：
- **并发手段**：多线程/多连接（两个数据库会话或并发 HTTP 请求）同时扣同一账户/库存。
- **结果断言**：总账守恒（账户余额之和不变）；余额 = 初始 − 成功次数×单价、库存 = 初始 − 成功数，且永不为负、不超卖。
- **失败断言**：超过余额/库存的成功次数只能是允许值；多余请求应返回 409/400 或数据库 `1205/1213`，且失败后重试不重复扣（**幂等**：同一订单号只生效一次）。
- **落库断言**：最终用 `db_assert`/SQL 查余额、订单条数、流水条数与预期一致。
- **异常注入**：流程中途抛异常/强制回滚，两边余额都应回到初始（原子性）。

### 6.11 用户答卷与批改

（待作答后补：题号 + 题目 + 用户答案 + 得分 + 正确说法）

## 7. 下一步

MySQL 两课收尾（索引 + 事务）。按原计划进入 **AI 第 1 段：AI 赋能测试平台**——
先打通大模型 API（Key 放环境变量，不进仓库），再做“用例生成 + 程序校验器 + 失败归因”。
