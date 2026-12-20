# MySQL 第一课：索引与 EXPLAIN（2026-12-20）

> 目标：用一张 20 万行的表，亲手看到「没索引 51ms → 有索引 0.0066ms」，
> 会用 `EXPLAIN` / `EXPLAIN ANALYZE` 读出 `type / key / rows / Extra`，
> 并实测 10 种会让索引失效或改变计划的写法。
> 容器：`mysql-lab`（mysql:8.0.46，无 `-p`，全程 `docker exec`）。

## 0. 准备：建库建表灌数据

```powershell
docker run -d --name mysql-lab -e MYSQL_ROOT_PASSWORD=root mysql:8.0
docker exec mysql-lab mysqladmin -uroot -proot ping      # 等约 10 秒直到 mysqld is alive
docker exec -it mysql-lab mysql -uroot -proot
```

```sql
CREATE DATABASE lab;
USE lab;
CREATE TABLE products (
  id INT PRIMARY KEY AUTO_INCREMENT,
  name VARCHAR(64),
  category VARCHAR(32),
  price INT,
  stock INT
);
SET SESSION cte_max_recursion_depth = 300000;
INSERT INTO products (name, category, price, stock)
WITH RECURSIVE seq(n) AS (
  SELECT 1 UNION ALL SELECT n + 1 FROM seq WHERE n < 200000
)
SELECT CONCAT('auto-', n),
       ELT(1 + n % 5, 'electronics', 'books', 'clothes', 'food', 'toys'),
       1 + (n * 37) % 500,
       n % 50
FROM seq;
```

- `PRIMARY KEY AUTO_INCREMENT`：主键自带索引（聚簇索引），叶子存整行。
- `cte_max_recursion_depth`：MySQL 递归 CTE 默认最多 1000 层，20 万行要先放宽（SESSION 级）。
- `ELT(1+n%5, ...)` 轮流取 5 个分类；`price = 1+(n*37)%500` 让价格分散；`name` 唯一。

## 1. 环境坑（真实踩过）

| 现象 | 原因 | 处理 |
|---|---|---|
| `failed to connect to the docker API at npipe://...dockerDesktopLinuxEngine` | Docker Desktop 没启动（重启后） | 开 Docker Desktop，等 Engine running；`docker version` 出现 `Server:` 段；`docker start mysql-lab` |
| `ports are not available: exposing port 3306 ... bind` | 本机原生 **MySQL80** 服务占了 3306 | 去掉 `-p 3306:3306`（只需 `docker exec`，不需要映射） |
| `mysqladmin: Access denied for user 'root'@'localhost'` | 容器启动头几秒在初始化，临时实例 root 还是空密码，带 `-proot` 被拒 | 等 10 秒左右再 ping |
| 第一次 A/C 都是 `type=ref`、`0.00 sec`，无对比 | **索引昨天已被建过**（`CREATE INDEX` 报 `ERROR 1061 Duplicate key name`）；A 测的其实是有索引 | `SHOW INDEX FROM products;` 确认 → `DROP INDEX idx_products_name ON products;` 后重测 |

## 2. 核心对照：无索引 vs 有索引

`SELECT * FROM products WHERE name = 'auto-123456'`

| 列 / 指标 | 无索引 | 有索引 `idx_products_name` |
|---|---|---|
| `type` | **ALL** | **ref** |
| `possible_keys` | NULL | idx_products_name |
| `key` | **NULL** | **idx_products_name** |
| `key_len` | NULL | 259 |
| `ref` | NULL | const |
| `rows`（预估） | 199518 | 1 |
| `filtered` | 10.00 | 100.00 |
| `Extra` | Using where | NULL |
| `EXPLAIN ANALYZE` 实际 | `Table scan on products` actual 0.534..51.3ms，**rows=200000**；总计 61.7ms | `Index lookup on products using idx_products_name` **0.0301..0.031ms**（第二次 0.0066ms），rows=1 |
| 查不存在 `auto-999999` | Table scan 200000 行，25.9ms 后才回 0 行 | Index lookup 0.00406ms，rows=0 |

- 查得到：约 **2000~4000 倍** 差距（不是几倍，是「扫 20 万行」对「树 2 层 + 取 1 行」）。
- 查不到同样受益：无索引必须扫完才能说「没有」；有索引树里定位不到就回 0 行。
- 客户端 `(0.00 sec)` 四舍五入到 0.01 秒，0.03ms 和 4ms 都显示 0.00 → **判断快慢/真假看 `EXPLAIN` 的 `key` 和 `EXPLAIN ANALYZE` 的 `actual time`**。

### EXPLAIN 各列速查

| 列 | 含义 |
|---|---|
| `id` / `select_type` / `table` | 查询块编号 / 简单查询 SIMPLE / 表名 |
| `partitions` | 分区信息，无分区为 NULL |
| `type` | 访问方式：`system > const > eq_ref > ref > range > index > ALL`（ALL=全表扫） |
| `possible_keys` | 可能可用的索引（NULL=优化器看不到候选） |
| `key` | **实际选中的索引**（NULL=没用索引） |
| `key_len` | 用了索引的字节数，可看出复合索引用到第几列 |
| `ref` | 拿什么与索引比：`const`=常量，`const,const`=多个常量列 |
| `rows` | 优化器**预估**扫描行数（不是返回行数） |
| `filtered` | 引擎返回后满足条件的百分比估计 |
| `Extra` | `Using where`（server 层过滤）、`Using index`（覆盖索引，不回表）、`Using index condition`（索引下推） |

### EXPLAIN ANALYZE

- 8.0.18+；**真的执行**查询并附上 `(actual time=首行..末行 rows=实际行数 loops=次数)`，把上面预估的 cost/rows 与实际对照。
- 树自底向上执行：`Table scan`（50万行级耗时）→ `Filter`（上层耗时含下层，不要相加）。
- ⚠️ 对 `UPDATE/DELETE` 会真改数据，用前想清楚。

### key_len 公式（utf8mb4：1 字符最多 4 字节）

- `VARCHAR(N)`：`N*4 + 2`（变长长度前缀；N*4>255 需要 2 字节）+ `1`（允许 NULL 再加 1）
- `INT`：`4 + 1`（允许 NULL）
- name `VARCHAR(64)` 可空 = 256+2+1 = **259**；`category VARCHAR(32)` 可空 = 128+2+1 = **131**；`price INT` 可空 = **5**；复合 `(category, price)` 全用上 = **136**。
- `NOT NULL` 的列不加可空那 1 字节（自测里 `VARCHAR(64) NOT NULL` = 258）。

## 3. 破坏实验：哪些写法用不上索引（实测）

| # | 写法 | EXPLAIN 结果 | 原理解释 |
|---|---|---|---|
| 1 | `WHERE name = 123456`（字符串列比数字） | ALL；`possible_keys` 有值但 **key=NULL** | 隐式类型转换：把列的值转成数字再比，转换后不保序，索引失效 |
| 2 | `WHERE LEFT(name,11) = 'auto-123456'` | ALL；possible_keys 都 NULL | 列上套函数：索引里存的是原值顺序，算出来的值不在树里 |
| 3 | `WHERE name LIKE '%123456'` | ALL / key=NULL | 前导模糊，不知道区间起点 |
| 4 | `WHERE name LIKE 'auto-123456%'` | **range** / idx / Using index condition | 前缀确定 → 区间扫描；索引下推先用索引列过滤再回表 |
| 5 | `SELECT id, name ...` | ref / **Using index** | 覆盖索引：要的列都在索引叶子里，不用回表 |
| 6 | `SELECT * ...` | ref / Extra NULL | 要回表取整行 |
| 7 | 复合 `idx_cat_price(category, price)`，两列等值 | ref / key_len=**136** / ref=const,const / rows=400 | 两列都用上 |
| 8 | 只用 `category='books'` | ref / key_len=**131** / rows=81526 | 最左列可用；但区分度低（5 个分类），要抓 8 万行 |
| 9 | 只用 `price = 163` | ALL / key=NULL | 最左前缀：跳过最左列整棵树用不上 |
| 10 | `category='books' AND price > 400` | range / key_len=136 / Using index condition / rows=14398 | 范围列只能划定区间，不能等值精确定位，后续靠索引下推过滤 |

## 4. 索引怎么和这行数据联系起来（回表）

- 二级索引叶子存 **(索引列的值, 主键 id)**；主键（聚簇索引）叶子存**整行**。
- `WHERE name='auto-123456'` 的 7 步：优化器选索引 → 读根页 → 页内二分/比较，选子页 → 到叶子页定位 `(name, id=123456)` → 拿 id 去主键树查整行（**回表**）→ 返回；只要 `id,name` 则跳过回表（Using index）。
- 页大小 16KB：叶子条目约 21B → 一页约 700 条 → 20 万行约 290 个叶子页，一个根页带得住 → 树高 2 层；聚簇树整表约 500 页。
- 所以有索引读 2~4 个页，无索引扫 200000 行/500 页 → 时间差几个数量级。
- 覆盖/范围/失效都从「树里按什么排序」推出来：排序的键是原始列值，任何对列做计算/转换、不在前缀上的条件，都无法用来定位。

## 5. 「给张三单独建一个索引不是更快？」讨论

- B+ 树已经「一次建树、所有值同等待遇」：一页叶子装几百个值，查谁都是 2~3 页。
- 单值映射的问题：事先不知道会查谁；每值一份目录成本爆炸；只能等值不能范围/排序；重复值多时退化成大列表。
- 真正等价物是 **哈希索引**（等值 O(1)，不支持范围；Memory 引擎）/ InnoDB 的**自适应哈希 AHI**（引擎自动给热 key 建快路径）。
- 判断索引值不值：看 `Cardinality`（区分度）。name 约 20 万/20 万 → 值钱；category 只有 5 → 走了索引要抓 8 万行，反而可能选 ALL。

## 6. 自测 10 题（闭卷，得分 8.0/10 压线通过）

1. `type=ALL / key=NULL / Extra=Using where` 说明这条 SQL 是怎么执行的？—— **1.0**（全表扫、无可用索引、server 层再过滤）
2. `WHERE name = 123456`（varchar）`possible_keys` 有值，为什么 `key` 是 NULL？—— **0.5**（说了类型不一致，没说「转换作用在列上、转后不保序」）
3. `name VARCHAR(64) NOT NULL` utf8mb4 的 `key_len`？—— **1.0**（258：64×4+2，NOT NULL 无 +1）
4. 复合 `(category, price)`：`WHERE price=163` 走不走？`category='books' AND price>400` 的 key_len 与原因？—— **0.5**（最左前缀对；key_len 错，应为 131+5=136）
5. `SELECT *` 与 `SELECT id, name` 的 Extra 差别？—— **1.0**（回表 vs Using index）
6. 二级索引叶子存什么？回表？何时不用？—— **1.0**（索引列值+主键；覆盖索引）
7. 为何差几千倍而不是几倍？—— **0.5**（说了扫全表 vs 定位，缺「20万行/500页 vs 4页」的量级对比）
8. `%x` 与 `x%` 的区别、Using index condition？—— **1.0**（前导模糊无起点；前缀确定走范围；索引下推）
9. `actual time=0.0301..0.031` 两个数？为何不看 `(0.00 sec)`？—— **1.0**（首行/末行耗时；客户端 0.01s 四舍五入）
10. 「加了索引为什么还是慢」至少 3 种写法 —— **0.5**（三类列对，但没逐条解释原理）

## 7. 面试话术（一段）

> 排查慢 SQL 第一步 `EXPLAIN`，看 `type`（ALL=全表扫）、`key`（NULL=没用索引）、`rows`；
> 索引用不上常见于隐式类型转换、列上套函数、前导模糊、复合索引违反最左前缀；
> 要精确耗时和实际行数用 `EXPLAIN ANALYZE`。二级索叶子存主键，`SELECT *` 要回表，覆盖索引可免。
> 加不加索引先看区分度（Cardinality）和查询形态，不是加了就一定快。

## 8. 下一步

第 2 课：**事务与隔离级别**（两个 `mysql>` 窗口：脏读 / 不可重复读 / 幻读，实测 + 破坏实验）。
