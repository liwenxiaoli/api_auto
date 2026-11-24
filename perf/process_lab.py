"""
进程实验：同样的纯 Python 活，换成【多进程】就能真并行

用来回答一个高频困惑："Python 不是同一时刻只有一个线程在跑吗？
那多开进程凭什么能绕开 GIL？"

答案：GIL 是【每个进程各有一把】，不是全机器一把。
      4 个 Python 进程 = 4 把 GIL = 4 个核可以各自跑一个线程。

三组对照（都是纯 Python 计算，总工作量完全相同）：

  基准：1 个进程跑 800 万次
  2 进程：各跑 400 万次
  4 进程：各跑 200 万次

  预期 4 进程倍率 ≈ 0.25 —— 和 gil_lab.py 里 hashlib 的 0.25 一样，
  而【多线程】跑同样的代码倍率是 1.08（白干）。

跑法：
    python -u perf/process_lab.py
"""

import os
import time
from concurrent.futures import ProcessPoolExecutor

W = 8_000_000   # 基准工作量，和 gil_lab.py 保持一致，方便对照


def python_work(n):
    """纯 Python 计算：执行期间必须持有 GIL"""
    total = 0
    for i in range(n):
        total += i * i
    return total


def noop(_):
    return 0


def run_many(workers):
    """起 workers 个进程，各自干 W/workers 的活"""
    with ProcessPoolExecutor(max_workers=workers) as ex:
        # 预热：先把进程拉起来（Windows 上 spawn 一个进程要几十到上百毫秒），
        # 不然这段启动开销会被算进计时里，把倍率搞脏
        list(ex.map(noop, range(workers)))

        start = time.perf_counter()
        list(ex.map(python_work, [W // workers] * workers))
        return time.perf_counter() - start


def main():
    print("机器 CPU 逻辑核数：", os.cpu_count())
    print()

    start = time.perf_counter()
    python_work(W)
    single = time.perf_counter() - start
    print(f"  1 个进程跑 {W:>10,} 次    : {single:6.3f} 秒")

    for workers in (2, 4):
        elapsed = run_many(workers)
        print(f"  {workers} 个进程各跑 {W // workers:>8,} 次 : {elapsed:6.3f} 秒"
              f"   倍率 {elapsed / single:.2f}")

    print()
    print("  倍率 < 1 = 真并行（多份 GIL 各跑各的）")
    print("  对照 gil_lab.py：同样的纯 Python 代码用【线程】跑，倍率是 1.08")


if __name__ == "__main__":
    main()
