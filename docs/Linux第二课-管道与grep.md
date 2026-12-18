# Linux 第二课：管道 `|` 与 `grep`（2026-12-18）

> 接着第一课。教材还是自己的 CI 和排查日志的真实场景。

## 一、管道 `|`

**一句话**：`|` 把前一个命令的输出，**递给**后一个命令当输入。

```
ps aux 的输出  →|→  grep sleep 的输入 → 屏幕
```

**和 `>` 的区别**：

| 写法 | 数据去哪 | 类比 |
|---|---|---|
| `>` | 写进**文件**（存起来以后看） | 录进磁带 |
| `\|` | 直接给**下一个命令**（当场处理） | 当面递过去 |

**管道是单向的**：左边出、右边入；右边没接管道就输出到屏幕。

## 二、grep 四个开关

| 开关 | 意思 | 实测 |
|---|---|---|
| 不带 | 大小写敏感 | `grep ERROR /tmp/log.txt` → 1 行 |
| `-i` | ignore case，忽略大小写 | `grep -i error /tmp/log.txt` → 2 行 |
| `-v` | invert，反向挑**不含**关键词的行 | `grep -v grep` 去掉 grep 自己 |
| `-c` | count，只数行数 | `grep -c -i error` → `2`；去掉 `-c` 输出内容本身 |

## 三、动手任务（WSL Ubuntu 实测）

| 任务 | 命令 | 结果 |
|---|---|---|
| 管道基本 | `ps aux \| grep sleep` | sleep 那行 + grep 自己那行 |
| 过滤 ERROR | `printf ... > /tmp/log.txt; grep ERROR` | 只输出 `ERROR bad`（小写漏掉） |
| `-i` | `grep -i error /tmp/log.txt` | `ERROR bad` + `error lower` |
| `-v` | `ps aux \| grep sleep \| grep -v grep` | 只剩 sleep 那行 |
| `-c` / `head` | `grep -c -i error /tmp/log.txt`、`ps aux \| head -n 3` | `2` / 前 3 行 |

## 四、破坏实验：`grep '[s]leep'`

**现象**：`ps aux | grep sleep` 输出两行（含 grep 自己）；`ps aux | grep '[s]leep'` 只有一行。

**原理**：

- `[s]leep` 是正则，`[s]` 匹配一个 s → **匹配效果 = `sleep`**（所以能匹配真 sleep 进程）
- 但 grep 自己的命令行字面是 `grep --color=auto [s]leep`，**带方括号，不含连续的 "sleep"**
- 所以匹配不到自己

> 类比：通缉令写"抓张三"（`[s]leep` 的匹配效果），你叫"张[三]"（grep 自己的字面），字面上对不上，抓不到你。

**两次踩空**：第一次没起 sleep，第二次 sleep 结束了。教训见 Q8。

## 五、自测题与答案（8 题，实测 7.9/10，补三句过关）

**Q1. 管道 `|` 和重定向 `>` 的区别？**
`|` 把前一个命令的输出递给后一个当输入（当场处理）；`>` 把输出写进文件（存起来）。
例：`ps aux | grep sleep` / `python mock/app.py > mock.log 2>&1`。

**Q2. `ps aux | grep sleep` 里数据怎么流？**
`ps aux` 的输出 → 管道 → `grep sleep` 的输入；grep 的输出 → 屏幕。
管道是**单向的**，不是"输入输出都从管道来"。

**Q3. 为什么会输出两行（含 grep 自己）？**
grep 执行时自己的命令行是 `grep --color=auto sleep`，含 "sleep"，被自己匹配上。

**Q4. `grep -v grep` 的作用？**
`-v` = invert，反向挑不含关键词的行。grep 自己那行含 "grep"，被排掉。

**Q5. `grep ERROR` 和 `grep -i error` 的区别？**
前者大小写敏感 → 1 行；后者忽略大小写 → 2 行。

**Q6. `-c` 是什么？去掉会怎样？**
count，只输出匹配行数（`2`）。去掉则输出匹配的两行内容本身。

**Q7. `grep '[s]leep'` 为什么能匹配真进程、不匹配自己？**
`[s]leep` 作为正则，匹配效果 = `sleep`；但 grep 自己的命令行字面是 `[s]leep`（带方括号），不含连续 "sleep"，所以匹配不到。

**Q8. "命令输出为空"怎么判断是命令错还是没数据？**
**不能只看 `$?`**——grep 没找到时两种情况都返回 1，分不出来。
正确方法：**先造数据再查**（`sleep 100 &` 后再 grep，查得到就是命令对）；或者先跑 `ps aux | head` 确认原始数据里有没有目标。

## 六、面试怎么讲

> CI 排查日志常用 `grep` 组合：`cat mock.log | grep -i error` 抓错误、`grep -c` 数错误条数、
> `grep -v grep` 排除噪声。管道是单向的，左边出右边入。
> 有个坑：`ps aux | grep sleep` 会匹配到 grep 自己，用 `grep '[s]leep'` 这个正则技巧能避开——
> 匹配效果是 sleep，但字面带方括号，所以匹配不到自己那条命令。

## 七、下一步

`tail -f mock.log`（实时盯日志）、`&&` 和 `||`（命令链）、变量 `$HOME` / `$PATH`——
这些在 CI 和日常排查里同样高频。
