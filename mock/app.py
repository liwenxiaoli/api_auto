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
            stock INTEGER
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

    # 前缀判断而不是等值判断：真实 token 每次都不同，只能校验格式
    if not auth.startswith("Bearer ") or not auth[7:].strip():
        return jsonify({"error": "unauthorized"}), 401

    # 读资源用 200；201 表示"新建了一个资源"，只有 POST 创建才用它
    # id 字段是必须有的：真实接口返回的用户一定有标识，"拿到的确实是某个用户"才有可断言的依据
    return jsonify({"id": 1, "email": "mock@mail.com", "name": "Mock User"}), 200


@app.route("/products", methods=["GET"])
def list_products():
    conn = get_conn()
    rows = conn.execute("SELECT id, name, price, stock FROM products").fetchall()

    products = [{"id": r[0], "name": r[1], "price": r[2], "stock": r[3]} for r in rows]
    return jsonify(products), 200


@app.route("/products", methods=["POST"])
def create_product():
    data = request.get_json()

    # ── 参数校验（2026-11-26 补：原来一个校验都没有，负数/0/"abc"/1e12 全能 201 入库）──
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

    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO products (name, price, stock) VALUES (?,?,?)",
        (data["name"], data["price"], data.get("stock", 0)),
    )
    conn.commit()                 # 落笔！不写就变"幽灵商品"
    new_id = cur.lastrowid

    return jsonify({
        "id": new_id,
        "name": data["name"],
        "price": data["price"],
        "stock": data.get("stock", 0),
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
