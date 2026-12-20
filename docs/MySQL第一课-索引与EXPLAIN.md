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

## 6. 自测 10 题（题目 + 用户答案 + 得分 + 正确答案，总分 8.0/10 压线通过）

### 6.1
**题目**：`type=ALL / key=NULL / Extra=Using where` 三个同时出现，说明这条 SQL 是怎么执行的？
**用户答案**：没有用任何索引定位数据，从表的第一个数据页开始逐行读到最后。 **得分 1.0**
**正确答案**：`type=ALL` = 全表扫描；`key=NULL` = 没有使用索引（没有可用索引）；`Using where` = 存储引擎把每一行返回给 server 层后，再按 WHERE 条件过滤。整条 SQL 就是扫 200000 行（约 500 个 16KB 页），逐行拿 name 与常量比较。

### 6.2
**题目**：`WHERE name = 123456`（name 是 varchar），`possible_keys` 里明明有 `idx_products_name`，为什么 `key` 是 NULL、为什么不走索引？
**用户答案**：name 是字符串，123456 是数字两个不一样，不能按照数字定位，所以 key 是 null 的，不会走索引。 **得分 0.5**
**正确答案**：类型不一致触发**隐式类型转换**：MySQL 会把字符串列 name 的值转成数字（浮点数）再与 123456 比较；转换作用在列上（等价于对列套函数），转换后的值在索引里不按原来的顺序排列，B+ 树无法定位，只能全表扫。`possible_keys` 有值只表示“这列上有索引可选”，`key=NULL` 才是最终没选上。

### 6.3
**题目**：`name VARCHAR(64) NOT NULL`，utf8mb4，索引的 `key_len` 是多少？把它写成公式。
**用户答案**：64×4 > 255，64×4+2 = 258。 **得分 1.0**
**正确答案**：**258**。公式：`VARCHAR(N)` = N×4 字节（utf8mb4 每字符最多 4 字节）+ 2 字节长度前缀（N×4 > 255 需 2 字节，否则 1 字节）+ 1 字节（允许 NULL 才加）。64×4=256，256+2=258；NOT NULL 不加那 1。对比：我们表里的 name 允许 NULL，所以实测 `key_len=259`。

### 6.4
**题目**：复合索引 `(category, price)`：`WHERE price = 163` 走不走索引？`WHERE category='books' AND price > 400` 的 `key_len` 是多少、为什么 `price` 不能帮你“定位”到某一行？
**用户答案**：不走，它前面还有 category，索引长度 256+4；它是大于 400，只能分范围不能具体定位。 **得分 0.5**
**正确答案**：`price=163` 不走（**最左前缀**：跳过最左列 category，整棵 `idx_cat_price` 用不上，EXPLAIN `type=ALL / key=NULL`）。`key_len`：category `VARCHAR(32)` utf8mb4 可空 = 32×4+2+1 = 131；price `INT` 可空 = 4+1 = 5；合计 **136**（EXPLAIN `type=range / key_len=136 / Using index condition`）。`price > 400` 是范围条件，只能在 category 相同的那批行（约 4 万行）里划一个区间、靠索引下推逐个过滤，不像等值那样精确落到单行；且范围列后面的索引列无法继续用于定位。

### 6.5
**题目**：同一个索引，`SELECT *` 和 `SELECT id, name` 的 `Extra` 有什么不同？为什么？
**用户答案**：前者没有 Using index 需要回表，后者有 Using index 不需要回表。 **得分 1.0**
**正确答案**：`SELECT id, name` → `Extra=Using index`：id、name 都在二级索引的叶子里（**覆盖索引**），不用回表；`SELECT *` → `Extra=NULL`：二级索引叶子只有 name+id，缺 category/price/stock，必须拿 id 回主键树再查一次整行（回表）。

### 6.6
**题目**：二级索引的叶子节点存的是什么？什么叫“回表”？什么时候不用回表？
**用户答案**：索引列的值 + 该行主键值；覆盖索引出现 Using index 不用回表。 **得分 1.0**
**正确答案**：二级索引叶子存 `(索引列值, 主键 id)`；主键树（聚簇索引）叶子存整行。**回表** = 从二级索引叶子拿到主键 id，再去主键树查一次取整行。查询需要的列全在二级索引里时（如 `SELECT id, name`）→ 覆盖索引，`Extra=Using index`，不用回表。

### 6.7
**题目**：同一条查询无索引 51.3ms、有索引 0.0066ms，为什么能差几千倍而不是几倍？
**用户答案**：无索引（51.3ms）：整张表从上到下每页都读一遍；有索引精确定位。 **得分 0.5**
**正确答案**：工作量差几个数量级：无索引要逐行读 **200000 行**（聚簇树约 500 个页）并逐行取 name 比较；有索引是 B+ 树 2 层（根页+叶子页）+ 回表 2 页 ≈ **4 个页**取到 1 行。200000 行 vs 1 行、500 页 vs 4 页 → 实测差约 2000~4000 倍（缓存命中后 0.0066ms）。

### 6.8
**题目**：`LIKE '%123456'` 和 `LIKE 'auto-123456%'` 为什么一个 ALL 一个 range？`Using index condition` 什么意思？
**用户答案**：第一个前缀不确定，第二个前缀确定，索引下推，where 条件可以用索引先来判断一遍先。 **得分 1.0**
**正确答案**：索引叶子按 name 字典序排：`auto-123456%` 起点确定 → 定位到区间起点后沿叶子链表 range 扫；`%123456` 起点未知，B+ 树没法定位只能全表扫（ALL）。`Using index condition` = 索引下推（ICP）：范围/前缀条件先用索引里的列过滤一遍，减少回表次数，再把剩下的回表取完整行。

### 6.9
**题目**：`EXPLAIN ANALYZE` 里 `actual time=0.0301..0.031` 两个数字分别代表什么？为什么不能看客户端显示的 `(0.00 sec)` 判断快慢？
**用户答案**：第一个是返回第一行的时间，第二个是返回最后一行的时间；客户端只显示 0.01 两位小数，不够精确。 **得分 1.0**
**正确答案**：两个数字是“吐出第一行”和“吐完最后一行”的累计耗时（毫秒）。客户端显示精确到 0.01 秒（两位小数）：0.03ms 和 4ms 都显示 `0.00 sec`，包不住差别；精确耗时看 `EXPLAIN ANALYZE` 的 `actual time`，判断走没走索引看 `EXPLAIN` 的 `type/key`。

### 6.10
**题目**：面试题“我加了索引为什么还是慢”，至少说出 3 种会让索引用不上的写法，并各用一句原理解释。
**用户答案**：对索引列做函数 `WHERE id+1=100`；隐式类型转换 `WHERE name=123456`；前导模糊 `WHERE name LIKE '%123456'`。 **得分 0.5**
**正确答案**：三类都列对了，但缺逐条原理解释：① **列上做运算/函数**（`id+1=100`、`LEFT(name,11)=…`）：索引存的是原始值的顺序，计算后的值在树里没有顺序 → 失效；② **隐式类型转换**（varchar 列与数字比较）：MySQL 把列值转成数字再比，转换后的值不保序 → 失效；③ **前导模糊** `%xxx`：不知道区间起点，只能全表扫。还可答：复合索引违反最左前缀、OR 两侧有非索引列、优化器估 rows 太大主动放弃索引等。

**合计**：1.0+0.5+1.0+0.5+1.0+1.0+0.5+1.0+1.0+0.5 = **8.0 / 10**（≥8 通过）

## 7. 面试话术（一段）

> 排查慢 SQL 第一步 `EXPLAIN`，看 `type`（ALL=全表扫）、`key`（NULL=没用索引）、`rows`；
> 索引用不上常见于隐式类型转换、列上套函数、前导模糊、复合索引违反最左前缀；
> 要精确耗时和实际行数用 `EXPLAIN ANALYZE`。二级索叶子存主键，`SELECT *` 要回表，覆盖索引可免。
> 加不加索引先看区分度（Cardinality）和查询形态，不是加了就一定快。

## 8. 下一步

第 2 课：**事务与隔离级别**（两个 `mysql>` 窗口：脏读 / 不可重复读 / 幻读，实测 + 破坏实验）。
