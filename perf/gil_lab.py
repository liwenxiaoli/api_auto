"""
GIL 实验：亲眼看见"GIL 锁什么、不锁什么"

两个对照实验，总工作量完全相同，只改"线程数"：

  实验 A：纯 Python 计算  →  预期：2 线程比 1 线程【更慢】
  实验 B：C 层哈希计算    →  预期：2 线程比 1 线程【更快】

为什么 A 会慢？因为同一时刻只有 1 个线程能进 Python 解释器执行字节码，
         第 2 个线程只能排队，还要额外付"抢锁 + 切换"的钱。
为什么 B 会快？因为 hashlib 是 C 语言写的，算大块数据时会主动【释放 GIL】，
         此刻两个线程可以真的同时跑在两个核上。

跑法：
    python -u perf/gil_lab.py

结论怎么读：看每组数字的"倍率"再说话，见输出末尾。
"""

import hashlib
import threading
import time


# ---------------- 实验 A：纯 Python 计算（GIL 管得死死的那种） ----------------

def python_work(n):
    """纯 Python 循环：每推进一条字节码都得握着 GIL"""
    total = 0
    for i in range(n):
        total += i * i
    return total


# ---------------- 实验 B：C 层计算（会释放 GIL 的那种） ----------------

DATA = b"x" * (1024 * 1024)  # 1MB，超过 hashlib 释放 GIL 的阈值（2048 字节）


def c_work(n):
    """hashlib 是 C 实现，算大块数据时释放 GIL"""
    for _ in range(n):
        hashlib.sha256(DATA).hexdigest()


# ---------------- 计时工具 ----------------

def run_single(func, n):
    """单线程跑完全部工作量"""
    start = time.perf_counter()
    func(n)
    return time.perf_counter() - start


def run_multi_threads(func, n, threads):
    """开 threads 个线程，总工作量和单线程相同"""
    part = n // threads

    def worker():
        func(part)

    workers = [threading.Thread(target=worker) for _ in range(threads)]
    start = time.perf_counter()
    for t in workers:
        t.start()
    for t in workers:
        t.join()
    return time.perf_counter() - start


def report(title, func, n, unit=""):
    print(f"\n{'=' * 66}")
    print(f"{title}")
    print(f"{'=' * 66}")

    single = run_single(func, n)
    double = run_multi_threads(func, n, 2)
    quad = run_multi_threads(func, n, 4)

    print(f"  1 个线程跑 {n:>6} 次        : {single:6.3f} 秒")
    print(f"  2 个线程各跑 {n // 2:>6} 次    : {double:6.3f} 秒   倍率 {double / single:.2f}")
    print(f"  4 个线程各跑 {n // 4:>6} 次    : {quad:6.3f} 秒   倍率 {quad / single:.2f}")
    print(f"  （三组总工作量完全相同，唯一变化是线程数）")

    best = min(double, quad)
    if best >= single * 0.95:
        print(f"  → 【多线程没有收益】最好的也只到单线程的 {best / single:.2f} 倍")
    else:
        print(f"  → 【多线程真的加速了】最好只需单线程的 {best / single:.2f} 倍耗时")
    return single, double, quad


def main():
    print("机器 CPU 逻辑核数：", end="")
    try:
        import os
        print(os.cpu_count())
    except Exception:
        print("未知")

    print("\n说明：每组实验的总工作量完全一样，唯一变化的是「用几个线程」。")

    # 实验 A：纯 Python
    a = report(
        "实验 A：纯 Python 计算（for 循环累加）", python_work, 8_000_000
    )

    # 实验 B：C 层哈希
    b = report(
        "实验 B：C 层计算（hashlib.sha256 算 1MB 数据）", c_work, 240
    )

    # 汇总
    print(f"\n{'=' * 66}")
    print("怎么读这个结果")
    print(f"{'=' * 66}")
    print(f"  实验 A（纯 Python）最好倍率 = {min(a[1], a[2]) / a[0]:.2f}   → 接近 1 = 多线程白干")
    print(f"  实验 B（C 层代码）最好倍率 = {min(b[1], b[2]) / b[0]:.2f}   → 小于 1 = 多线程真加速")
    print()
    print("  同一个 Python 进程，为什么一个没收益、一个真加速？")
    print("  → 差别不在「有没有释放 GIL」，而在「放下的那一次，能放多久」。")
    print()
    print("  纯 Python：每推进一小段字节码就要握着 GIL（约 5ms 会被强制切走，")
    print("             但下一个线程同样得握着才能跑）→ 换个人接着单核跑，")
    print("             还要多付抢锁 + 切换的钱，所以倍率 ≈ 1.0，线程越多越亏。")
    print("  C 层代码：hashlib 算 1MB 期间一次放手几百微秒~毫秒级，算完才回来抢锁")
    print("             → 4 个线程真能同时跑在 4 个核上。")
    print()


if __name__ == "__main__":
    main()
