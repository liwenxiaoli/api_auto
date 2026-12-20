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

## 6. 自测 10 题（讲解版）

1. ACID 各指什么？对应实验里哪个现象/操作？—— 原子性=ROLLBACK 撤 -50；一致性=转账后总账正确；隔离性=B 看不到未提交 50、行锁排队；持久性=COMMIT 后新会话可见。
2. `autocommit=1` 为何还要 `BEGIN`？不写直接 UPDATE 会怎样？—— 每条语句自成事务立即提交，`ROLLBACK` 撤不了；`BEGIN` 挂起自动提交，到 COMMIT/ROLLBACK 才结束。
3. 实验 1 里 B 的 SELECT 为何不等锁？—— 快照读（MVCC），不加锁、读已提交旧版本。
4. 实验 2 里 B 的 UPDATE 为何卡 20.74 秒？谁放的锁？A 一直不提交会怎样？—— 当前读要先拿 `id=1` 行写锁；锁由 A 的 UPDATE 持有到事务结束；超时 50s 报 `ERROR 1205`。
5. 解锁后为何是 60 不是 110？当前读 vs 快照读？—— 当前读读最新已提交 50，+10=60；快照读读旧版本 100。
6. 脏读/不可重复读/幻读各是什么？—— 读到未提交（RU 下 B 读 50 后回滚消失）；同事务读同一行两次值变（RC 100→50）；同事务范围查询行集变化（RC count 2→3）。
7. 四种隔离级别各防什么？默认？—— 见上表；MySQL 默认 RR，Oracle/PG 默认 RC。
8. InnoDB RR 怎么让同一事务两次读一样？—— read view + undo 版本链（MVCC），不是锁全表。
9. RR 下 SELECT 与 UPDATE 读的版本一样吗？还有幻读吗？—— 不一样（快照读 vs 当前读）；标准 RR 仍有幻读，InnoDB 用 next-key lock 挡住大多数，但“先快照读再当前读 UPDATE 范围”仍可能出现。
10. 并发扣款/扣库存怎么设计断言？—— 多线程/多连接并发；总账守恒、不为负、成功数=允许数、失败返回 4xx 或 1205/1213、幂等（同单号只扣一次）、异常注入后回滚到初始。

## 7. 下一步

MySQL 两课收尾（索引 + 事务）。按原计划进入 **AI 第 1 段：AI 赋能测试平台**——
先打通大模型 API（Key 放环境变量，不进仓库），再做“用例生成 + 程序校验器 + 失败归因”。
