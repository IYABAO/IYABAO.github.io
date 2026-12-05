---
title: "从只能人机对话到能被脚本调用：给 CLI 加一次性模式时踩过的四个判定"
date: 2026-12-05T10:30:00+08:00
draft: false
slug: "2026-12-05-cli-oneshot-mode-boundaries"
tags: ["Go", "CLI", "工程实践", "自动化", "踩坑记录"]
categories: ["工程实践"]
description: "一个只支持 REPL 的聊天 CLI，管道喂进去会变成「每行一次模型调用」，输出里还混着 你> 和 AI> 两个提示符。这篇讲把它改成可被脚本调用时真正要拍板的四个判定：怎么认定「有输入」、stdout 该只放什么、退出码怎么让 && 读懂、系统提示词怎么回落与重置。附先红后绿的 5 个新测试、7 个测试全 PASS，以及假 SSE 服务端上的四条真命令读数（0/0/1）。"
---

> 说明：本文所有读数都来自本机一次真实改动：公开仓库 `github.com/IYABAO/go-chat-cli` 的提交 `9a81aa2`。命令可以直接照抄复现；文中不出现任何凭据、内部路径与个人信息。

## 零、现象：管道喂进去，它按行收费

`go-chat-cli` 原本是一个很朴素的流式聊天 CLI：OpenAI 兼容端点、零第三方依赖、`bufio.Scanner` 读一行问一句。人在终端里用没问题，一旦想把它塞进脚本，问题立刻暴露。

先看改前的循环（`def1e2d:main.go`）：

```go
scanner := bufio.NewScanner(os.Stdin)
for {
    fmt.Print("你> ")
    if !scanner.Scan() { break }
    input := strings.TrimSpace(scanner.Text())
    ...
    fmt.Print("AI> ")
    full, err := streamChat(client, *baseURL, *apiKey, *model, history)
```

把人话翻译成行为，是这样三件事：

| 你做的事 | 它实际做的事 |
|---|---|
| `echo "总结这段日志" \| go-chat-cli` | 打印 banner 和 `你> `，把这一行当成 REPL 的一轮对话；下一次 `Scan` 读到 EOF 退出 |
| `cat app.log \| go-chat-cli` | **每一行都发一次模型请求**。300 行日志就是 300 次调用，每次输出前还印着 `AI> ` |
| `go-chat-cli --prompt "..."` | `flag provided but not defined: -prompt`，退出码 2 |

第一行看起来「能用」，但它不满足脚本的第一条要求：**输出必须是数据，不能是界面**。第二行则是事故：管道不是「一次输入」，而是「一行一轮」。

所以这次改动的目标不是「加个 flag」，而是让同一个二进制在两个互斥的合同下工作：

- 人在终端里：保留 banner、提示符、多轮历史；
- 脚本/CI 里：一次输入、一次输出、stdout 只有回答、退出码表达成败。

真正要拍板的是四个判定。

## 一、判定一：「有输入」不能只看 flag 是不是空

最直觉的实现是「`--prompt` 有值就走一次性模式」。但它有三种边界：

1. `--prompt ""`：flag 存在但值为空，算不算有输入？
2. 没给 `--prompt`，但 stdin 是管道：算不算有输入？
3. stdin 被重定向到文件、或者被 CI 接到 `/dev/null`：怎么区分「人在终端」和「没有输入」？

Go 里没有「stdin 是不是终端」的标准库函数，只能看文件模式：

```go
func isTerminal(f *os.File) bool {
    fi, err := f.Stat()
    if err != nil { return true } // 拿不到就按交互处理，宁可多留界面
    return fi.Mode()&os.ModeCharDevice != 0
}
```

判定顺序写成了这样：先把 `--prompt` 去空白，非空就用它；为空且 stdin 不是终端，就把 stdin 整段读进来当一个问题的输入；两者都为空才进 REPL。

这里有一个刻意的取舍：**`--prompt ""` 不触发一次性模式**，因为空问题没有语义；**读 stdin 用 `io.ReadAll` 而不是逐行**，因为管道里的换行属于问题的一部分（日志、diff、报错栈都需要保留换行），而不是「下一轮对话」。

`Stat()` 失败时返回 `true`（按交互处理），是保守选择：宁可多打一次 banner，也不要把一个交互会话误判成空输入直接退出。

## 二、判定二：stdout 是数据通道，不是聊天窗口

一次性模式最容易被忽略的是输出污染。改前的 stdout 里有三类东西：

- banner：`go-chat-cli (模型: ..., 端点: ...)`；
- 提示符：`你> `、`AI> `；
- 回答正文和结尾换行。

对终端用户，这些是体验；对 `$(...)`、`| jq`、CI 日志，它们是垃圾。改后的合同是：

- 一次性模式 stdout **只写回答正文**，成功后补一个换行；
- 错误一律写 stderr，不写 stdout；
- 请求失败时**不补换行、不输出半截答案当成功**（流式过程中已经吐出的片段无法收回，这一点在第六节明说）。

实现上把原来直接打印的 `streamChat` 拆成两层：`streamChat` 保留签名，内部转调 `streamChatTo(os.Stdout, ...)`；新函数接受 `io.Writer`，一次性模式传 `os.Stdout`，测试传 `bytes.Buffer`。这样「输出到哪里」变成参数，测试才能断言「stdout 里到底有什么」。

配套的断言很直白：跑一次 `runOnce`，拿 buffer 比对，必须**逐字等于** `"Hello from fake\n"`，且请求体里 `stream=true`、`Authorization: Bearer ...`、`messages[0].role=system`。

## 三、判定三：退出码是脚本唯一能读懂的「成败」

改前有一个更隐蔽的问题：REPL 里请求失败只打一行 stderr，然后 `continue`。脚本拿到的是退出码 0——`go-chat-cli ... && next-step` 会在模型调用失败后继续往下跑。

一次性模式必须把成败编码进退出码：

| 情况 | 退出码 | stderr |
|---|---|---|
| 正常回答 | 0 | 空 |
| 缺 key / 参数错 | 1 | `错误: 请设置 OPENAI_API_KEY 或用 --key 传入` |
| 读 stdin 失败 | 1 | `错误: 读取标准输入失败: ...` |
| HTTP 非 200 / 网络失败 | 1 | `请求失败: ...` |

代码上只做一件事：`runOnce` 返回 error，`main` 里 `fmt.Fprintln(os.Stderr, ...)` 后 `os.Exit(1)`；成功路径不 `os.Exit`，让 defer 正常跑完。

这里也顺手统一了错误前缀：以前混着「请求失败」「错误」，现在参数/输入类统一 `错误:`，网络类保持 `请求失败:`，方便脚本 `grep`。

## 四、判定四：默认提示词要能回落，也要能重置

`--system` 看起来只是多一个字符串参数，但它牵动三处语义：

1. 启动时第一条 history 用 `--system` 的值；
2. `--system ""` 或全空白时回落到默认（`你是一个有用的助手。`），而不是把空 system 发给模型；
3. REPL 的 `/reset` 回到**本次启动传入的 system**，而不是硬编码的默认串。

第 3 点最容易写错：原代码 `/reset` 里写死了默认提示词，如果只改启动那一条，`/reset` 会把用户刚设的角色悄悄换掉。这次把默认串提成常量 `defaultSystem`，`buildHistory(system string)` 统一处理「去空白 + 回落」，启动和 `/reset` 都走它。

测试用了一个空 system 的用例：传 `"   "`，断言请求体里的 `system.content` 等于默认串；再传 `"you are a reviewer"`，断言原样透传。

## 五、怎么证明：先红后绿，再用假服务端跑四条真命令

改动前仓库只有 2 个测试。这次先写 `oneshot_test.go`（5 个用例），再改代码，红灯是这样的：

```
undefined: runOnce
undefined: defaultSystem
undefined: readQuestion
undefined: streamChatTo
FAIL github.com/IYABAO/go-chat-cli [build failed]
```

改完之后的终态：

| 命令 | 结果 |
|---|---|
| `gofmt -w main.go oneshot_test.go` | 无输出 |
| `go vet ./...` | `VET_EXIT=0` |
| `go test ./... -count=1 -v` | 7 个测试函数全 `--- PASS`，0 FAIL，`ok github.com/IYABAO/go-chat-cli 0.430s` |
| `go build ./...` | `BUILD_EXIT=0` |

单元测试证明的是「函数行为」，还需证明「二进制在真实管道下真的这么干」。用 Python 起一个假 SSE 服务端（`127.0.0.1:18193`），它把每次请求体追加进本地日志，然后回两段 delta：`Hello`、` from fake`。四条真命令：

| 命令 | 退出码 | stdout | 其它证据 |
|---|---|---|---|
| `chat-new.exe --prompt hello` | 0 | 逐字 `Hello from fake` | 日志 `user.content="hello"` |
| `Get-Content q1.txt -Raw \| chat-new.exe` | 0 | 逐字 `Hello from fake` | 日志 `user.content="hello from pipe"` |
| `chat-new.exe --system "you are a reviewer" --prompt hi` | 0 | 正常回答 | 日志 `system.content` 原样透传 |
| `chat-new.exe --base-url http://127.0.0.1:18194 ...` | 1 | 空 | stderr `请求失败: Post ... connection refused` |

第三条同时验证了「启动参数生效」，第四条验证了「失败不污染 stdout、退出码非 0」。

把它接进脚本就变成一行：

```bash
if out=$(go-chat-cli --prompt "把这段报错归纳成三条") && [ -n "$out" ]; then
  printf '%s\n' "$out" >> report.md
fi
```

## 六、边界：这次没做的三件事

- **没有超时**：`http.Client{}` 仍是零值，上游卡死会一直等。这是下一篇要补的 `--timeout` + context 透传。
- **流式中途失败会留下半截输出**：已经写进 stdout 的 delta 收不回来，只能靠退出码告诉调用方「这次不算成功」；脚本要用 `out=$(...)` 拿到输出后再判断退出码，而不是边流边写文件。
- **交互模式没有行编辑/多行输入**：仍是 `bufio.Scanner`，方向键和粘贴多行都别指望；这次只保证「管道整段读入」。

另外，`isTerminal` 的判定依赖 `os.Stdin.Stat()` 的 `ModeCharDevice`。Windows 下实测 PowerShell 管道可用；Git Bash、重定向到 `/dev/null` 这类边界没有逐个测，属于已知未覆盖。

## 七、小结

给 CLI 加「一次性模式」，真正难的不是 flag 解析，而是四个合同：

1. **输入合同**：flag 非空优先，管道整段读，空问题不进一次性；
2. **输出合同**：stdout 只放数据，界面文本留给交互模式，错误走 stderr；
3. **退出码合同**：0 成功、1 失败，`&&` 和 CI 才读得懂；
4. **提示词合同**：空值回落默认，`/reset` 回到启动值，而不是写死。

四条都写进测试和真机命令之后，「能被脚本调用」才不是一句 README 里的形容词。

仓库：`https://github.com/IYABAO/go-chat-cli`（提交 `9a81aa2`，CI `success`）。
