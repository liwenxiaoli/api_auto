"""本地 mock 服务：给接口自动化提供"能碰数据库"的被测对象。

为什么要有它？
    escuelajs 的数据库在人家服务器上，我们碰不到，只能做接口断言。
    自己搭一个，就同时有了两条通道：HTTP 调接口 + sqlite3 直连查库。

启动：python mock/app.py
"""
from pathlib import Path
import sqlite3
from waitress import serve
from flask import Flask, jsonify, request

app = Flask(__name__)
import threading
_local = threading.local()

# 用绝对路径：不管从哪个目录启动，库文件都固定在本文件旁边
# （写相对路径 "shop.db" 会建在"当前工作目录"，换目录跑就找不到 —— 今天踩过的坑）
DB = str(Path(__file__).resolve().parent / "shop.db")

# 业务上限（测试替身自己定的规则）：价格不能超过 10 万。
# 定这个数的唯一目的，是让"边界"成为一个**确定的点** —— 没有确定的点，
# 就没法测"上限本身"和"上限+1"，边界值分析也就无从下手。
MAX_PRICE = 100000

def get_conn():
    """每个线程复用自己的连接，不再每次新建"""
    if not hasattr(_local, "conn"):
        conn = sqlite3.connect(DB, timeout=10)
        # WAL：读操作不再锁数据库文件（读 -shm 共享内存），多进程共享同一个库也能并行读
        # 实测（400 用户 / 50 秒 ×3）：吞吐 2281 → 2376 RPS，P50 13ms → 8ms
        conn.execute("PRAGMA journal_mode=WAL")

        # ⚠️ 下面两个都是"验证瓶颈用的实验开关"，测完必须删，不要留在默认代码里：
        #   PRAGMA synchronous=NORMAL（连接级）
        #     阶段 7：证明 fsync 是写瓶颈（318 → 1139）
        #     阶段 15：测出 NORMAL 态真实上限 1700 RPS（325 → 1700，×5.2）
        #   PRAGMA wal_autocheckpoint=10000（连接级）
        #     阶段 16：在稳定区 1500 做 A/B，p95 5.23ms → 2.59ms、max 314ms → 168ms，
        #     证实 WAL checkpoint 是尾部延迟的来源；但临界点 1700 附近不可归因
        # 连接级 PRAGMA 不写进库文件，必须在 get_conn() 里给每条连接各设一次
        # 详见 docs/POST压测全过程-改动记录.md 阶段 7 / 15 / 16
        _local.conn = conn
    return _local.conn



def init_db():
    conn = get_conn()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS products (
            id    INTEGER PRIMARY KEY,
            name  TEXT,
            price REAL,
            stock INTEGER,
            category TEXT
        )
    """)
    conn.commit()



@app.route("/auth/login", methods=["POST"])
def login():
    """登录：会成功，也会拒绝。

    为什么不能"永远返回 201"：如果登录永远成功，那"密码错误"和"缺字段"两条用例
    就永远测不到真东西 —— 一个不会失败的校验等于没有校验。
    """
    data = request.get_json() or {}          # 传了非 JSON 时 get_json() 会返回 None，用 or {} 兜住
    email = data.get("email")
    password = data.get("password")

    # ① 缺字段 → 400。这是"请求格式不合法"，不是"身份不对"，所以不能用 401
    if not email or not password:
        return jsonify({"message": "email 和 password 必填"}), 400

    # ② 密码不对 → 401。真实项目这里要比对数据库里的哈希，测试替身用固定密码即可
    if password != "mock123":
        return jsonify({"message": "Unauthorized"}), 401

    # ③ 成功 → 201 + token（沿用 escuelajs 的习惯，创建出 token 算新建资源）
    return jsonify({"access_token": "mock-token-for-test"}), 201


@app.route("/auth/profile", methods=["GET"])
def profile():
    """带 token 查当前用户。给 test_auth 提供两个分支：有 token（200）/ 没 token（401）。

    为什么要有 401 这一支：无 token 的用例是"鉴权"这条分支的唯一代表，
    少了它，整套用例都在证明"有权限时能查"，没一条证明"没权限时会被挡"。
    """
    auth = request.headers.get("Authorization", "")   # 没这个头时得到空字符串，不是 None

    # 不只看格式，还要比对 token 本身。
    # 只校验 "Bearer " 前缀的话，随便编一个串都能过 —— 于是「假 token 会被拒绝」那条用例
    # 永远绿（假绿）。测试替身必须能拒绝，否则用例只是在证明自己写的假服务很宽容。
    if not auth.startswith("Bearer ") or auth[7:].strip() != "mock-token-for-test":
        return jsonify({"error": "unauthorized"}), 401

    # 读资源用 200；201 表示"新建了一个资源"，只有 POST 创建才用它
    # id 字段是必须有的：真实接口返回的用户一定有标识，"拿到的确实是某个用户"才有可断言的依据
    return jsonify({"id": 1, "email": "mock@mail.com", "name": "Mock User"}), 200


@app.route("/products", methods=["GET"], strict_slashes=False)
def list_products():
    """列表查询：支持 limit / offset / name 关键字 / price_min / price_max。

    为什么要做过滤参数：公网那 8 条商品用例里，有 3 条在测分页和关键字搜索。
    靶子搬过来以后，这些参数必须真的生效，否则用例要么红、要么变成"传了也不管"的空跑。
    """
    conn = get_conn()

    limit = request.args.get("limit", type=int)
    offset = request.args.get("offset", type=int) or 0
    name = request.args.get("name")
    price_min = request.args.get("price_min", type=float)
    price_max = request.args.get("price_max", type=float)

    # 上下限颠倒 = 请求本身不合法，跟"缺必填字段"同属 400，不是 404，也不是"返回空数组"。
    #   选 400 而不是空数组：静默返回空，调用方分不清"没有商品"和"参数写反了"。
    #   ⚠️ 判断"传没传"必须用 is not None —— price_min=0 是合法值，而 `if 0:` 是假。
    #   ⚠️ 用 > 不用 >= —— min == max 是合法的单点查询（查价格为 99 的商品），不能拒。
    if price_min is not None and price_max is not None and price_min > price_max:
        return jsonify({"error": "price_min 不能大于 price_max"}), 400

    sql = "SELECT id, name, price, stock FROM products"
    conds, args = [], []
    if name:
        conds.append("name LIKE ?")
        args.append(f"%{name}%")          # 关键字搜索用模糊匹配，不是等值
    if price_min is not None:
        conds.append("price >= ?")
        args.append(price_min)
    if price_max is not None:
        conds.append("price <= ?")
        args.append(price_max)
    if conds:
        sql += " WHERE " + " AND ".join(conds)

    # limit 必须带 offset 才分页，缺省就把整表返回 —— 分页用例才能测出"第二页确实不同"
    if limit is not None:
        sql += " LIMIT ? OFFSET ?"
        args += [limit, offset]

    rows = conn.execute(sql, args).fetchall()
    products = [{"id": r[0], "name": r[1], "price": r[2], "stock": r[3]} for r in rows]
    return jsonify(products), 200


@app.route("/products/<int:pid>", methods=["GET"], strict_slashes=False)
def get_product(pid):
    """按 id 查详情：给「查询详情 / 查不存在的商品」两条用例提供 200 与 404 两个分支。

    404 是这里唯一正确的选择：资源不存在不是"请求格式错"（400），
    也不是"服务端崩了"（500）。公网那个站返回 400，属于设计缺陷 ——
    自己的靶子不必复制别人的缺陷。
    """
    conn = get_conn()
    row = conn.execute(
        "SELECT id, name, price, stock FROM products WHERE id = ?", (pid,)
    ).fetchone()

    if row is None:
        return jsonify({"error": "not found"}), 404

    return jsonify({"id": row[0], "name": row[1], "price": row[2], "stock": row[3]}), 200


@app.route("/products", methods=["POST"], strict_slashes=False)
def create_product():
    data = request.get_json()

    # ── 参数校验（2026-11-26 补：原来一个校验都没有，负数/0/"abc"/1e12 全能 201 入库）──
    # ⓪ name 必填且非空（2026-12-02 补）
    #    原来直接写 data["name"]：缺 name 时 KeyError → 500（不是 400）；
    #    空串 "" 也能过，于是库里多出一条没有名字的商品。
    #    判断"有没有"用 is not None 不行 —— 空串和空白串也是没有名字。
    name = data.get("name")
    if not isinstance(name, str) or not name.strip():
        return jsonify({"error": "name 必填且不能为空"}), 400

    price = data.get("price")            # 用 get 不用 []：没传 price 时是 None，不会 KeyError 变 500

    # ① 必须是数字。bool 要单独排掉 —— isinstance(True, int) 是 True，Python 里 bool 是 int 子类
    if isinstance(price, bool) or not isinstance(price, (int, float)):
        return jsonify({"error": "price 必须是数字"}), 400

    # ② 必须大于 0。别写 if not price —— 0 是 falsy，判断会反
    if price <= 0:
        return jsonify({"error": "price 必须大于 0"}), 400

    # ③ 必须不超过业务上限。边界值：上限本身合法（100000 放行），上限+1 拒绝（100001 → 400）
    if price > MAX_PRICE:
        return jsonify({"error": f"price 不能超过 {MAX_PRICE}"}), 400

    # ④ stock 可选（缺省 0），传了就必须是非负整数（2026-12-03 补）
    #    原来完全没有校验：stock=-5 直接 201 入库，库存为负等于"卖出不存在的货"。
    #    可选字段不能用 is not None 拒绝 —— 不传 stock 是合法请求，老客户端都这么传。
    #    bool 单独排掉：isinstance(True, int) 是 True，不排的话 stock=true 会被当成 1。
    #    暂不设上界：没有业务规则，硬编一个数会让"合法但很大"的请求被误拒。
    stock = data.get("stock", 0)
    if isinstance(stock, bool) or not isinstance(stock, int) or stock < 0:
        return jsonify({"error": "stock 必须是非负整数"}), 400

    # ⑤ category 必填，且必须是三个枚举值之一
    #    一个判断覆盖五种错法：None（不传）、123（非字符串）、
    #    ""、"   "（不在枚举里）、"books"（不在枚举里）
    category = data.get("category")
    if not isinstance(category, str) or category not in {"electronics", "clothing", "food"}:
        return jsonify({"error": "category 必须是 electronics / clothing / food"}), 400

    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO products (name, price, stock, category) VALUES (?,?,?,?)",
        (name, price, stock, category),
    )

    conn.commit()                 # 落笔！不写就变"幽灵商品"
    new_id = cur.lastrowid

    return jsonify({
        "id": new_id,
        "name": name,
        "price": price,
        "stock": stock,
        "category": category,
    }), 201


@app.route("/products/<int:pid>", methods=["DELETE"])
def delete_product(pid):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("DELETE FROM products WHERE id = ?", (pid,))   # WHERE 不能漏
    conn.commit()
    deleted = cur.rowcount

    if deleted == 0:
        return jsonify({"error": "not found"}), 404
    return jsonify({"deleted": pid}), 200


@app.route("/reset", methods=["POST"])
def reset():
    """测试专用：清空表，保证用例从干净状态开始。"""
    conn = get_conn()
    conn.execute("DELETE FROM products")
    conn.commit()

    return jsonify({"reset": True}), 200

if __name__ == "__main__":
    import sys

    # 端口从命令行读，不传就用 5000：python mock/app.py 5001
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 5000

    if len(sys.argv) > 2:
        DB = str(Path(sys.argv[2]).resolve())

    init_db()
    # connection_limit 从 1000 提到 10000：k6 的密集建连会撞穿 1000，表现为 connection refused
    # （400 用户 FULL 配置：4.85% 失败 → 0.00%）。
    # ⚠️ 代价：Windows 的 select() 最多监视 512 个句柄，限制放宽后连接堆得更多时，
    # 报错会从"拒绝连接"变成 ValueError: too many file descriptors in select()，
    # 也就是"更晚、更响地崩"。本机单进程能验证的上限就在 400~500 并发这一档。
    serve(app, host="127.0.0.1", port=port, threads=4, connection_limit=10000)
