# Linux 第一课：从自己的 CI 脚本学 shell（2026-12-18）

> 教材就是 `api_auto/.github/workflows/smoke.yml` 里「启动 mock 服务」那一块。
> 不讲通用教程，只讲**自己项目里真实用到的命令**。

```bash
python mock/app.py > mock.log 2>&1 &
for i in $(seq 1 30); do
  if curl -sf http://127.0.0.1:5000/products > /dev/null; then
    echo "mock 已就绪"
    exit 0
  fi
  sleep 0.5
done
echo "mock 启动超时"
cat mock.log
exit 1
```

## 一、五个命令 / 机制

| 写法 | 干什么 | 为什么这么写 |
|---|---|---|
| `> mock.log` | 把**标准输出**写进文件 | 日志落盘，事后能查 |
| `2>&1` | 把**标准错误**合并到标准输出 | 报错也要进同一个文件，否则看不到 |
| `&`（结尾） | **后台运行** | 不加会卡住——mock 是常驻服务永不结束，后面的 pytest 永远跑不到 |
| `curl -s` | silent，不显示进度条 | 轮询只要结果，不要刷屏 |
| `curl -f` | HTTP ≥ 400 时返回非 0 | **最关键**：没它 404 也返回 0 → 轮询误判"已就绪" → pytest 全 ConnectionError |
| `> /dev/null` | 丢掉响应正文 | 轮询只看退出码（0/非 0），不看内容 |
| `$(seq 1 30)` | `seq` 生成 1..30；`$()` 命令替换 | 把输出当字符串塞回原位置，循环 30 次 |
| `exit 0` / `exit 1` | 给 CI 的成败信号 | 0=绿继续 → 1=红停住 |
| `cat mock.log` | 失败时把日志打到 CI 控制台 | 否则只知道"超时"，不知道为什么 |

## 二、动手任务（在 WSL Ubuntu 里跑的实测）

| 任务 | 命令 | 实测结果 |
|---|---|---|
| 后台进程 | `sleep 60 &` + `ps aux \| grep sleep` | `[1] 608`，提示符立刻返回 ✅ |
| 重定向 | `echo "hello" > /tmp/test.txt` + `cat /tmp/test.txt` | `hello` ✅ |
| `curl -sf` | 正常页 / 404 页 | `0` / `22` ✅ |
| 循环 | `for i in $(seq 1 3); do echo "第 $i 次"; done` | 三行 ✅ |

**破坏实验**：把 `-f` 去掉，curl 404 页 → `echo $?` 返回 **0**。
—— 这就是 CI 假绿的来源：轮询以为服务好了，其实没有。

## 三、自测题与答案（8 题，实测 5/10 后补课过）

**Q1. `> mock.log 2>&1` 分别重定向什么？**
`>` 把标准输出写进 mock.log；`2>&1` 把标准错误合并到标准输出。合起来：正常日志 + 报错都进同一个文件。

**Q2. `&` 去掉会怎样？**
mock 常驻不结束，shell 一直等它；CI 卡在启动这步，pytest 永远跑不到。

**Q3. `curl -sf` 的 `-s` 和 `-f`？为什么 `-f` 最关键？**
`-s` 不显示进度条；`-f` 让 HTTP ≥ 400 返回非 0（实测 404 → 22）。
没 `-f` → 404 也返回 0 → 轮询第一次就"成功" → pytest 一片 ConnectionError。

**Q4. `> /dev/null` 丢掉什么？为什么敢丢？**
丢掉响应正文。轮询只看退出码，不看内容。

**Q5. `$(seq 1 30)` 干什么？**
`seq 1 30` 生成 1..30；`$()` 是命令替换——执行命令，把输出当字符串塞回来。循环 30 次。

**Q6. `exit 0` / `exit 1` 的作用？去掉 `exit 1` 会怎样？**
0=成功（CI 绿继续），1=失败（CI 红停止）。
去掉 `exit 1`：最后一句 `cat mock.log` 成功 → 退出码 0 → 服务没起来 CI 却是绿的 → pytest 一片 ConnectionError。

**Q7. 失败分支的 `cat mock.log` 干什么？**
把服务日志打到 CI 控制台。没有它，只知道"启动超时"，不知道为什么（端口占用/模块没装/语法错），得自己复现。

**Q8. 看到 CI 一片 ConnectionError，怎么倒推回"漏了 `-f`"？**

```
① ConnectionError = 连不上（不是 AssertionError）
② 看「启动 mock」那步耗时：
   正常等 1-2 秒才绿（轮询了几次）→ 真起来了
   秒绿（0 秒就过）              → 第一次就成功了，服务其实还没绑端口
③ 为什么第一次就成功？→ curl 没成功也返回 0 → 少写了 -f
```

**一句话**：ConnectionError 不是测试的错，是"环境没就绪"；秒绿的启动步骤 + 连不上 = 轮询退出码判断失效。

## 四、面试怎么讲

> 我 CI 里启动 mock 的那段 shell 自己写过：后台 `&` 起服务、`> log 2>&1` 收日志、
> `curl -sf` 轮询就绪。踩过 `-f` 的坑——不加它，404 也返回 0，轮询第一次就"成功"，
> pytest 全 ConnectionError。还强调 `exit 1` 和 `cat mock.log`：
> 前者让 CI 变红，后者把失败原因留在 CI 页面上。

## 五、下一步

管道 `|` 和 `grep`：`ps aux | grep sleep`、`cat mock.log | grep ERROR`——
CI 里排查日志常用的组合。
