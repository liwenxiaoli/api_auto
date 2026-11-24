"""
写锁实验：亲眼看见"第二个写入者必须等第一个放锁"

不测吞吐，直接测【等待时间】—— 这是最硬的一种证据：
让第一个写入者拿到写锁后故意不放（模拟"一个写事务正在处理"），
再让第二个写入者去写，看它被挡住多久。

  对照 1：两个人写【同一个库】 → 第二个要一直等到第一个 COMMIT
  对照 2：两个人写【各自的库】 → 第二个立刻就能写

为什么不用"比吞吐"来证明锁？试过了，测不出来：
  在 synchronous=OFF 下 SQLite 快到 0.57µs/行，瓶颈变成内存带宽和 GIL，
  锁的墙被淹没了。真实的 1476→3143 之所以能看到锁，
  是因为每笔请求还有 HTTP 解析、事务、checkpoint，锁持有时间长得多。
  —— 这也正是当时要起"两个完整服务进程"而不是写个脚本的原因。

跑法：
    python -u perf/lock_lab.py
"""

import os
import sqlite3
import tempfile
import threading
import time

TMP = tempfile.mkdtemp(prefix="lock_lab_")
HOLD_SECONDS = 2.0   # 第一个写入者拿住锁多久不放


def new_db(name):
    """建库 + 建表 + 切 WAL"""
    path = os.path.join(TMP, name)
    conn = sqlite3.connect(path, isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=OFF")
    conn.execute("CREATE TABLE t(id INTEGER PRIMARY KEY, v TEXT)")
    conn.close()
    return path


def measure_wait(holder_db, waiter_db, tag):
    """holder 先拿锁并持住 HOLD_SECONDS 秒，waiter 去写 waiter_db，量它等了多久"""
    c1 = sqlite3.connect(holder_db, isolation_level=None, timeout=60)
    waited = []

    def waiter():
        # 连接必须在用到它的那个线程里创建，否则 sqlite3 直接拒绝
        c2 = sqlite3.connect(waiter_db, isolation_level=None, timeout=60)
        start = time.perf_counter()
        c2.execute("BEGIN IMMEDIATE")            # IMMEDIATE：一开始就要写锁
        c2.execute("INSERT INTO t(v) VALUES('b')")
        c2.execute("COMMIT")
        waited.append(time.perf_counter() - start)
        c2.close()

    c1.execute("BEGIN IMMEDIATE")                # 第一个写入者拿到写锁
    c1.execute("INSERT INTO t(v) VALUES('a')")

    th = threading.Thread(target=waiter)
    th.start()
    time.sleep(HOLD_SECONDS)                     # 故意不放锁
    c1.execute("COMMIT")                         # 放锁了，看第二个能不能立刻冲进来

    th.join()
    c1.close()

    print(f"  {tag:<30} 第二个写入者等了 {waited[0]:5.2f} 秒")
    return waited[0]


def main():
    shared = new_db("shared.db")
    db_a = new_db("a.db")
    db_b = new_db("b.db")

    print("=" * 70)
    print(f"写锁实验：第一个写入者拿住写锁 {HOLD_SECONDS} 秒不放")
    print("=" * 70)
    print()

    same = measure_wait(shared, shared, "两个写入者 → 同一个库")
    diff = measure_wait(db_a, db_b, "两个写入者 → 各自的库")
    again = measure_wait(shared, shared, "再来一次：同一个库（复现）")

    print()
    print(f"  同一个库：被挡住约 {same:.1f} / {again:.1f} 秒 —— 必须等前一个 COMMIT")
    print(f"  各自的库：被挡住约 {diff:.2f} 秒 —— 没有共享的锁，各写各的")
    print()
    print("  这就是「单写者锁」：锁的是【整个数据库文件】，同一时刻只放 1 个人进去写。")
    print("  加线程、加进程都还在抢这一把锁 —— 所以 1476 卡住不动。")
    print(f"\n  临时库文件在：{TMP}（系统临时目录，可不管）")


if __name__ == "__main__":
    main()
