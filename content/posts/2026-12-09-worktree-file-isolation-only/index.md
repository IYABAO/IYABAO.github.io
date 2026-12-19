---
title: "worktree 只隔离文件：506 文件仓 277 秒对 20 秒"
date: 2026-12-09T19:54:02+08:00
draft: false
slug: "2026-12-09-worktree-file-isolation-only"
tags: ["git", "Go", "AI Agent", "并发", "工程效能"]
categories: ["工程实践"]
description: "git worktree 只隔离工作树这一层。我在一个 506 文件的 Go 仓库上拆出两棵链接树实测：磁盘每棵 14.5 MB、建树 2-3 秒、首构建 277 秒对 20 秒（13.8 倍）。真正决定并行能不能跑起来的是缓存共享，不是文件隔离。"
sources:
  - https://git-scm.com/docs/git-worktree
  - https://pkg.go.dev/cmd/go
  - https://go.dev/ref/mod
  - https://code.claude.com/docs/en/common-workflows
faq:
  - question: "git worktree 能隔离构建缓存吗？"
    answer: "不能。worktree 只隔离工作区文件和 HEAD、index 这类每棵树独有的文件，对象库、仓库配置、hooks 共享，Go 的 GOCACHE 与 GOMODCACHE 更是全机共享。实测同一仓库两棵链接树首次构建 277.26 s 与 20.03 s，相差 13.8 倍，差的正是共享缓存。"
  - question: "拆一棵 worktree 要占多少磁盘、花多少时间？"
    answer: "506 个 Go 文件的仓库里，链接树 14.5 MB，是主工作树 79.29 MB 的 18.3%；建树耗时 3.33 s 与 2.23 s，接近「开一个目录」。三棵树的磁盘成本合计 43.5 MB，可以忽略。"
  - question: "并行跑多个 agent 会话，真正该担心的冲突是什么？"
    answer: "不是文件被覆盖，而是构建缓存争用、CPU 与内存争用、端口冲突、测试库冲突。前三项里缓存争用已实测（13.8 倍差），CPU/内存、端口、测试库三项本文未实测，属机制推论。"
howto:
  - name: "在仓库里挂两棵 detach 链接树"
    text: "git worktree add --detach $env:TEMP\\wt_test1 HEAD，再执行一次指向 wt_test2，两棵树共用主仓对象库。"
  - name: "量磁盘与建树耗时"
    text: "统计链接树递归占用（含 .git），记录 worktree add 耗时，算出相对主工作树的体积占比。"
  - name: "清空构建缓存后分别首构建"
    text: "go clean -cache 后分别在主树与链接树执行 go build ./...，记录耗时，得到缓存冷启动差距。"
  - name: "复算比值并定位差异来源"
    text: "把两次耗时相除得到倍数，用 go env GOCACHE / GOMODCACHE 确认两棵树指向同一缓存目录，即证明差异来自共享缓存而非文件隔离。"
---

> **一句话结论**：`git worktree` 只隔离「工作区文件」这一层。一个 506 个 Go 文件的仓库拆出两棵链接树，每棵占磁盘 14.5 MB（主工作树的 18.3%），建树耗时 3.33 s / 2.23 s；但首次构建耗时 277.26 s 与 20.03 s，相差 13.8 倍——因为 Go 的构建缓存 `GOCACHE` 与模块缓存 `GOMODCACHE` 是全机共享的，不随 worktree 隔离。
>
> **实测条件**：git 2.52.0、Go 1.26.10、Windows amd64，仓库 `open-code-review` @ `216dcf5`（506 个 `.go` 文件，源码 4.22 MB）。测试日期 2026-12-09，命令与复算步骤见文末「复算方式」。
>
> **适用边界**：并发构建的 CPU/内存争用、端口冲突、测试库冲突三项为机制推论，本文未实测。

三个 agent 同时改一个仓库，直觉上的担心是互相踩文件：A 改到一半，B 把同一个文件覆盖了，两边都在编译同一份代码，谁都说不清最后跑的是谁。

`git worktree` 看起来正好治这个。一个仓库挂出多棵工作树，各自一份文件，互不干扰。Claude Code 甚至在[官方文档](https://code.claude.com/docs/en/common-workflows)里单列一节 "Run parallel sessions with worktrees"，把并行会话和 worktree 绑在一起。

但 worktree 只隔离了**一层**。我用一个 506 个 Go 文件的仓库实测了三件事，得出一个不太舒服的结论：**文件隔离的账很好算、也很便宜；真正贵的是构建，而构建缓存恰恰是全局共享的**。

## 隔离押在哪一层

先看官方原话。[git 文档](https://git-scm.com/docs/git-worktree)里对 `worktree add` 的描述是：

> The new worktree is linked to the current repository, sharing everything except per-worktree files such as HEAD, index, etc.

关键词是 "sharing everything except"。除了 HEAD、index 这类每棵树独有文件，**其余全部共享**：对象库共享（所以不需要复制 `.git`），仓库配置共享，hooks 共享。这条定位决定了 worktree 的能力边界——它管的是"同一份历史、多个检出"，不是"多个独立环境"。

现下主流的三类控制面产品都把并行隔离押在这上面：一个任务一个 worktree，会话之间不共享工作目录。这个选择本身没错，因为它解决的是最容易感知的冲突（文件被改）。问题在于，当一个团队或一个人真的把三个会话同时跑起来，冲突会从文件层挪到另外几层去。

## 第一笔账：磁盘，便宜得出乎意料

实验对象是一个 506 个 `.go` 文件、源码合计 4.22 MB 的开源仓库（HEAD `216dcf5`，`go.sum` 19,689 B）。环境 git 2.52.0 / Go 1.26.10 / Windows amd64。方法很简单：用 detach 方式挂出两棵链接树，量尺寸，量耗时。

```powershell
git worktree add --detach $env:TEMP\wt_test1 HEAD
git worktree add --detach $env:TEMP\wt_test2 HEAD
```

| 指标 | 主工作树 | 链接树 #1 | 链接树 #2 |
|---|---|---|---|
| 递归占用（含 .git） | 79.29 MB | 14.5 MB | 14.5 MB |
| `worktree add` 耗时 | — | 3.33 s | 2.23 s |
| 相对主树体积 | 100% | 18.3% | 18.3% |

链接树只有主树的 18.3%，原因很直接：对象库没复制。`git -C <tree> rev-parse --git-common-dir` 指回主仓的 `.git`——两棵树共用一份对象库和一份历史，只额外摊开一份工作区文件。

建树两到三秒。这个量级意味着"开一棵树"的开销接近"开一个目录"，而不是"克隆一个仓库"。**如果你担心的只是磁盘，三棵树的成本是 43.5 MB，可以忽略。**

## 第二笔账：构建，贵且不在树的账上

贵的地方在这里。同样是 `go build ./...`，两棵树上的耗时是：

| 场景 | 耗时 |
|---|---|
| 链接树 #1 首次构建 | 277.26 s |
| 链接树 #2 首次构建 | 20.03 s |

同一台机器、同一个 commit、同样的源码，第二棵比第一棵快 **13.8 倍**。这不是因为第二棵的文件更少，两棵都是 14.5 MB。差异来自缓存。

Go 官方对构建缓存的[说法](https://pkg.go.dev/cmd/go)是：

> The go command caches build outputs for reuse in future builds. The default location for cache data is a subdirectory named `go-build` in the standard user cache directory for the current operating system. The cache is safe for concurrent invocations of the go command.

本机 `go env GOCACHE` 输出 `C:\Users\<user>\AppData\Local\go-build`——**全局一份，和仓库、和 worktree 都没有绑定关系**。所以第一棵树把几百个包编进全局缓存之后，第二棵树的同名包直接命中，只剩链接、包加载这些按树重跑的部分。

这就是 worktree 隔离不了缓存的意思：文件是每棵树一份，编译产物是所有树共用一份。

模块缓存同理。`go env GOMODCACHE` 指向 `C:\Users\<user>\go\pkg\mod`，[官方模块参考文档](https://go.dev/ref/mod)里也写明：

> The cache may be shared by multiple Go projects developed on the same machine. The go command will use the same cache regardless of the location of the main module. Multiple instances of the go command may safely access the same module cache at the same time.

**这里要说清一个容易说反的点。** 官方两处都保证了并发安全：构建缓存 "safe for concurrent invocations"，模块缓存 "may safely access ... at the same time"。所以"三棵树同时构建会把缓存写坏"这个担心，按官方口径是不成立的——并发不会损坏缓存。

真正的风险是性能和资源，而这个我没实测，只能给方向：三棵树**同时**冷启动时，谁也没机会吃别人焐热的缓存，等于三份同时编译，CPU 与内存峰值叠在一起。我这轮测的是**顺序**构建（277 秒之后再跑第二棵），拿到的是"后发优势"；并发场景下这个优势会被抹掉多少，需要单独跑一轮才能说。这一条属于推论，不是结论。

## 除了文件，还有三样没被隔离

按同样的思路往下推，worktree 挂起之后，真正会影响并行能否跑起来的是这几层：

| 资源 | 是否被 worktree 隔离 | 证据等级 |
|---|---|---|
| 工作区文件 | 是 | 实测 + 官方原文 |
| 构建缓存 `GOCACHE` | 否，全局共享 | 实测（第二棵 20 s 命中） |
| 模块缓存 `GOMODCACHE` | 否，全局共享 | 官方原文 |
| 服务端口 | 否 | 推论，未实测 |
| `.env` 与环境变量 | 否（文件本身在树里，但指向的外部状态共享） | 推论，未实测 |
| 本地测试库 / 临时状态 | 否 | 推论，未实测 |

后三行必须标"推论"。我的实测只覆盖磁盘、建树耗时、构建耗时、缓存路径，没有起两个服务实例去撞端口，也没有跑两套测试去抢数据库。写到这里就该停，不能把"应该会冲突"写成"已经验证冲突"。

不过这三层的机制是清楚的：worktree 只改工作目录，不改进程环境。同一个 `.env` 会被两棵树读到同一份配置，同一个固定端口的服务在两棵树里各起一个必然撞，同一个本地 SQLite 或测试库被两个进程同时写就是另一回事。**这些都不在 worktree 的管辖范围，也不在任何控制面产品的 UI 里。**

## 判据：什么时候该开树，什么时候别开

把账算完，决策其实不复杂。四个判据：

| 场景 | 建议 | 理由 |
|---|---|---|
| 同一份代码要并行做多个方案，需要各自独立 diff | 开 | 文件隔离是刚需，磁盘与建树成本可忽略 |
| 同一套测试要在不同分支各跑一遍 | 开 | 工作区互不干扰，缓存还能复用 |
| 单任务串行改代码 | 不开 | 没有隔离收益，白付一次建树与首构建 |
| 服务要占固定端口，或多实例共享一个本地库 | 谨慎 | 文件隔离了，端口与数据没隔离，冲突照样发生 |

这张表最重要的一行是最后一行。它说明"开了三棵树"不等于"能同时跑三个服务"——前者是 git 的事，后者是端口分配和测试隔离的事。

## 收尾：把隔离当能力清单来验收

如果只记一句话：**别把 worktree 当"隔离"来买，把它当"文件层隔离"来用。**

验收清单可以写成五项，逐项确认而不是笼统信任：

1. 文件树：每树一份，`worktree add` 搞定。
2. 构建缓存：共享即意味着快，也意味着"某一棵把缓存清掉、全体返工"。要极端隔离就每棵设独立 `GOCACHE`，代价是每棵各付一次全量编译。
3. 模块缓存：默认共享，官方保证并发安全；网络受限或依赖频繁变动时才考虑独立。
4. 端口：给每棵树分配固定端口段，写进项目约定，别让它随机。
5. 环境与数据：每树独立 `.env`、独立测试库名，或干脆让测试跑在容器里。

可执行的最小组合是：`worktree` + 端口分配表 + 每树独立 `.env`。三样齐了，三个会话才真的能同时跑，而不是"文件不打架，运行起来互相打断"。

## 复算方式

如果你要在自己的仓库上重跑这套账，命令是这四条（PowerShell，Windows；Linux 把 `$env:TEMP` 换成 `/tmp`）：

```powershell
git worktree add --detach $env:TEMP\wt1 HEAD          # 建树
Get-ChildItem $env:TEMP\wt1 -Recurse -File -Force | Measure-Object Length -Sum   # 量体积
go -C $env:TEMP\wt1 build ./...                        # 首构建，计时
git worktree remove --force $env:TEMP\wt1; git worktree prune   # 清理，主仓无残留
```

跑完记得 `prune`。`worktree remove` 不动对象库，但会在主仓 `.git\worktrees` 留登记项，prune 之后 `git worktree list` 应该只剩主树一行。

---

测试环境只有一个 506 文件的 Go 仓库、Windows 平台、顺序构建。Linux 与数千文件的 monorepo 结论可能不同；并发构建的争用、端口冲突、测试库冲突都没有实测。文中标"推论"的三行，是我的机制推断，不是验证结果。
