---
title: "date 写成未来时刻：一次三绿全真、线上 404 的发布事故"
date: 2026-12-09T03:11:00+08:00
draft: false
slug: "2026-12-09-future-date-silent-build-skip"
description: "推送成功、流水线绿、产物目录有 HTML，三个信号全是真的，页面却 404。复盘一次 53 分 46 秒的发布事故：date 是构建期过滤器而不是元数据，以及怎么把这类静默过滤变成推不出去的失败。"
tags: ["Hugo", "发布流水线", "验收设计", "工程实践"]
categories: ["技术复盘"]
---

## 三个绿，一个 404

12-07 凌晨那次发布，我手里有三个绿灯。

`git push` 回显 `main -> main`，成功；托管侧的构建流水线跑完，绿；构建产物目录里躺着一排新生成的 HTML，看起来一切正常。

然后浏览器打开刚拿到的链接，404。

这篇文章复盘那 53 分 46 秒，重点不是「我手抖写错了日期」，而是为什么三个真绿灯、没有一个骗人，却同时漏掉了「这一篇没上线」这件事。漏得干干净净，连一条警告都没有。

## 事故时间线

| 时刻（+08:00） | 发生了什么 |
| --- | --- |
| 01:15:09 | 提交并推送文章，frontmatter 里 `date` 写成 `2026-12-07T10:00:00+08:00` |
| 01:20:19 | 触发托管侧重建，流水线 rc=0，产物目录有 HTML |
| 约 01:2x | 浏览器打开文章链接，404，先后怀疑路由、缓存、部署 |
| 02:08:55 | 把 `date` 改回 `2026-12-07T01:14:00+08:00` 后重新推送 |
| 约 02:1x | 页面 200，恢复正常 |

关键数字：`date` 比发布时刻晚了 8 小时 45 分。也就是「未来 8 小时 45 分」，一个非常大的窗口，大到本该很容易发现——但只要你不主动去看，它就一直不响。

## 根因：`date` 是构建期过滤器，不是元数据

我当时的直觉是错的：我以为 `date` 只是页面上显示的那行日期，写错了顶多显示不对。实际在 Hugo 里，`date` 参与构建判定。

Hugo 的两个默认值决定了这件事：

```toml
# 站点配置里根本没有这两行，等于用了默认值
buildDrafts = false   # draft: true 的页面不进输出
buildFuture = false   # date 在"现在"之后的页面不进输出
```

因为 `buildFuture` 默认是 `false`，构建的那一刻，Hugo 会拿每一篇的 `date` 去和「现在」比较。大于现在 → 这篇页面被排除在**全部**输出之外：HTML 没有、RSS 没有、sitemap 没有、JSON 索引没有。它就像不存在。

而这个过程**不报错、不警告、不改变退出码**。构建器认为自己做了一件完全正确的事：你说了这篇是未来稿，我就不发。这是文档里写明的行为，不是 bug。

`hugo --buildFuture` 能把它强行拉进产物里，但那只是诊断手段，不是修复——真正要修的是那个日期值本身。

## 为什么三个绿灯一个都没兜住

把每个信号摊开看，它们其实都在自己那一层说了真话：

| 信号 | 它真正证明的事实 | 它证明不了的事 |
| --- | --- | --- |
| `git push` 退出码 0 | 远端分支前进了，内容进仓了 | 内容是否被构建器采纳 |
| 流水线绿 | 构建进程跑完，退出码 0 | 这一篇是否在产物里 |
| `public/` 有 HTML | 站点能产出页面 | 这一篇能否产出页面 |
| 页面 404 | 这个 URL 此刻不存在 | 是路由问题、缓存问题，还是内容被过滤 |

四个信号各自成立，拼起来就是一个错误的整体结论。这是「绿灯证明流程走完」和「绿灯证明结果落地」之间的那道缝：流程越自动化，缝越大，因为每一环都只对自己那一步负责。

真正的验收锚只有一条：**打开最终 URL，拿到 200**。中间环节的绿，一个都不能替代它。

## 排查顺序：从最便宜的假设开始

下次遇到「推了但 404」，按这个顺序走，前四步都是秒级：

**第一步：看 `date` 和现在的关系。**

```powershell
$post = "content/posts/<slug>/index.md"
Select-String -Path $post -Pattern '^date:' | ForEach-Object { $_.Line }
(Get-Date).ToString("yyyy-MM-ddTHH:mm:sszzz")
```

两行一比，未来还是过去，一眼就清楚。这一步在本次事故里本可以在 1 分钟内结束战斗。

**第二步：用 Hugo 自己的视角看有没有「未来稿」。**

```powershell
hugo list future
```

有输出就是有页面被当成未来内容排除了，命令直接把这批文件列出来。这是 Hugo 自带的能力，比翻产物目录快得多。

**第三步：确认产物里到底有没有这一篇。**

```powershell
Test-Path "public\posts\<slug>\index.html"
```

`False` 说明构建确实没产出它；`True` 而线上 404，问题才轮到托管侧。

**第四步：把另外两个静默排除字段一起查了。**

| 字段 | 触发条件 | 后果 |
| --- | --- | --- |
| `draft: true` | 值为 true | 不进任何输出，无警告 |
| `date` 在未来 | 大于构建时刻 | 不进任何输出，无警告 |
| `expiryDate` 已过 | 小于构建时刻 | 从输出里消失，无警告 |
| `publishDate` 在未来 | 大于构建时刻 | 不计入发布，无警告 |

这四个是同一类问题：配置驱动的静默过滤。它们共同的特征是「默认行为是跳过而不是报错」，所以只能靠主动读数发现。

**第五步：最后才怀疑路由和缓存。**

```powershell
curl.exe -I "https://www.plbear.com/posts/<slug>/"
```

看状态码、看 `cache-control` / `age`。如果源站有、边缘 404，先清缓存再判断。注意这一步排最后：如果前面几步已经确认内容被过滤，清一百次缓存也没用。

## 把闸门前移：让「未来日期」变成推不出去的失败

事后再仔细看一遍 frontmatter，属于靠人肉补流程漏洞，下一忙起来还会忘。真正管用的是把它变成一道**fail-closed** 的闸门：判断不了就不放行，不满足就不许推。

我这边的闸门形状是这样的（伪代码级，思路比代码重要）：

```powershell
param([Parameter(Mandatory=$true)][string]$PostPath)

$ErrorActionPreference = "Stop"

# 1. date 必须在现在或过去
$dateLine = (Select-String -Path $PostPath -Pattern '^date:\s*(\S+)').Matches.Groups[1].Value
$date = [datetimeoffset]::Parse($dateLine)
$now  = [datetimeoffset]::Now
if ($date -gt $now) {
    Write-Host "FAIL date 在未来: $dateLine (now $($now.ToString('yyyy-MM-ddTHH:mm:sszzz')))"
    exit 1
}

# 2. Hugo 视角不许有未来稿
$future = hugo list future
if ($LASTEXITCODE -ne 0 -or $future) {
    Write-Host "FAIL hugo list future 非空"
    exit 1
}

# 3. 构建产物里必须真有这一篇
$slug = (Select-String -Path $PostPath -Pattern '^slug:\s*"?([^"\r\n]+)"?').Matches.Groups[1].Value
hugo --minify --quiet
if ($LASTEXITCODE -ne 0) { Write-Host "FAIL hugo 构建失败"; exit 1 }
if (-not (Test-Path "public\posts\$slug\index.html")) {
    Write-Host "FAIL 产物缺这一篇: $slug"
    exit 1
}

Write-Host "OK $slug date=$dateLine"
exit 0
```

三道判定，任何一道不过就 `exit 1`，推不出去。注意第三条：它检查的不是「`public/` 里有没有 HTML」，而是「`public/` 里有没有**这一篇**的 `index.html`」——前者是全局绿，后者才是这一篇的绿。原子粒度不同，兜住的东西就不同。

还有一个更省事的组合拳：日期不要手写。

```powershell
# 生成 frontmatter 的 date 行，永远取机器时钟
"date: " + (Get-Date).ToString("yyyy-MM-ddTHH:mm:sszzz")
```

```bash
# 类 Unix 环境等价写法
date +%FT%T%:z
```

手写时间等于把「未来」当成默认值：你写的时候永远在「现在」之前或之后跳一下，随手写整点、写「等会儿发」，就直接踩进去了。

## 这类坑不止发生在博客

时间字段被当成条件用的地方很多，形状完全一样：

| 场景 | 字段 | 条件不满足时的默认行为 |
| --- | --- | --- |
| 静态站点 | `date` 在未来 | 页面静默不构建 |
| 定时任务 | 生效时间在未来 | 静默不触发，不报错 |
| 证书 | `notBefore` 在未来 | 握手失败，但签发链全绿 |
| JWT | `nbf` 在未来 | 401，但签发环节成功 |
| 缓存 | `Expires` / `max-age` | 对象在源站，边缘说没到 |

共同点是：写入侧只把它当数据，读取侧把它当条件；条件不满足时，读取侧的默认动作是沉默跳过。所以排查这类问题，不要问「哪一环报错了」——答案是「没有任何一环报错」。要问的是「哪个字段被当成条件用，而它的值现在还不成立」。

## 三条结论

**一，验收锚必须落在最终事实。** 推成功、构建绿、产物有文件，都不等于上线。上线只有一个定义：最终 URL 返回 200。这也解释了为什么我要求自己每次发布都贴状态码和抓取时间，而不是贴一句「已发布」。

**二，静默过滤类配置必须有一条显式读数命令。** `draft` / `date` / `expiryDate` / `publishDate` 这四个字段靠肉眼扫不可靠，靠 `hugo list future` 和一条 `Test-Path` 才可靠。把读数写进发布清单，比「下次注意」有用一个数量级。

**三，能自动判的不要靠记。** 闸门的形式可以粗糙，位置必须对：错了就退，退在推送之前。事故的成本是 53 分 46 秒的排查加上一次额外的空提交重建；闸门的成本是写一次、跑 3 秒。

那次事故之后，我这边所有发布都从「三个绿」改成了「一个 200」。少一个可以自我安慰的信号，反而睡得更踏实。
