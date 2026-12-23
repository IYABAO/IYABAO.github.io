---
title: "联网搜索开了却 0 次检索：四类软失败"
date: 2026-12-23T21:20:00+08:00
draft: false
slug: "2026-12-23-enable-search-silent-failure"
tags: ["LLM", "API", "可观测", "工程实践", "RAG"]
categories: ["技术"]
description: "enable_search 传了、HTTP 200、答案也通顺，但搜索计数是 0。四类软失败：参数没进请求体、模型判定无需联网、策略与模型不匹配、协议选错。判据只有一个——响应里的搜索次数。"
sources:
  - https://help.aliyun.com/zh/model-studio/web-search
  - https://help.aliyun.com/zh/model-studio/compatibility-of-openai-with-dashscope
---

> **一句话结论**：**HTTP 200 只证明请求被接受，不证明搜索发生过。** 判断「联网搜索到底有没有跑」，唯一硬判据是响应里的搜索计数（`usage.x_tools.search.count`），它为 0 就是没搜——此时答案里哪怕写着「根据公开资料」，也是模型自己编的。
>
> **本篇数据口径**：不含我的私有调用日志。所有数字来自两份官方文档原文（2026-12-23 抓取，页面自注更新时间 2026-12-17），以及读者可自行复算的计数命令。复现段给出可直接跑的请求。

## 1. 现象：200 回来了，搜索没发生

调用链看起来完全正常：请求返回 200，`choices[0].message.content` 是一段通顺的中文答案，还带上了「截至最新公开信息」这种让人安心的措辞。唯一的问题是——**服务端一次搜索都没做**。

这类失败我按「软失败」记：不报错、不降级、不告警，只有内容悄悄变差。它比 400 难查，因为 400 会告诉你参数错了，而软失败把「参数没生效」伪装成「功能正常」。

下面四个分型，每一型都有官方文档的原文锚点，读者可以逐条核对。

## 2. 数据：五个可核对的口径

| 事实 | 值 | 出处（原文要点） |
|---|---|---|
| `enable_search` 默认值 | `False` | OpenAI 兼容页参数表：「False（默认）：关闭互联网搜索」 |
| `forced_search` 默认值 | `false` | 联网搜索页 search_options：「`true` 强制联网搜索；`false`（默认）由模型判断是否联网」 |
| `search_strategy` 取值 | 4 档：`turbo`（默认）、`max`、`agent`、`agent_max` | 联网搜索页 search_options |
| 搜索计费 | 每 1000 次 3 元（华北2 北京，turbo），同主账号前 2000 次免费 | 联网搜索页「计费说明」 |
| 单次成本 | 3 ÷ 1000 = **0.003 元/次** | 由上一条换算 |

第三条值得单独说：`turbo` 与 `max` 的差别是「速度优先」对「多源检索更全、响应更慢」；而 `agent`、`agent_max` 是另一套东西——文档写明「仅支持返回搜索来源，其他搜索配置不可用」。也就是说，**在 agent 策略下你调 `forced_search`、`freshness`、`assigned_site_list`，都是在给一个不吃这些参数的模式喂参数。**

## 3. 分型：四种「传了等于没传」

| 型 | 触发条件 | 现象 | 判据 |
|---|---|---|---|
| A 参数没进请求体 | Python SDK 把 `enable_search` 当普通 kwargs 传 | 200，无搜索 | 服务端根本没收到这个字段，搜索计数 0 |
| B 模型判定无需联网 | `enable_search: true` 但没设 `forced_search` | 200，答案像"基于知识" | 计数 0，且模型认为问题不涉及实时信息 |
| C 策略/模型不匹配 | 用 agent 策略还配其它搜索参数；或对 Kimi、GLM 用 `enable_search` | 200，部分参数静默失效 | 模型矩阵写明「不支持」 |
| D 协议选错 | 走 Responses / Anthropic 兼容却传 `enable_search` | 200，无搜索 | 该协议要用 `tools: [{type: "web_search"}]` |

**A 型最隐蔽，也最容易踩。** OpenAI 兼容页在 `enable_search` 的说明里直接写了配置方式：

> 配置方式为：`extra_body={"enable_search": True}`

`extra_body` 是 OpenAI Python SDK 的逃生口，用来塞 SDK 自己不认识的字段。如果把它写成 `client.chat.completions.create(..., enable_search=True)`，SDK 层就会拦下或忽略；而如果用裸 HTTP 请求，这个坑不存在。**同一个参数，SDK 路径和 HTTP 路径的写法不一样——这是「我明明加了参数」的第一来源。**

**B 型是产品设计，不是 bug。** 文档原话：`enable_search: true` 时「模型会基于其内部逻辑判断是否使用互联网搜索结果。若开启后未联网搜索，可优化提示词，或设置 `search_options` 中的 `forced_search` 参数开启强制搜索」。常见问题里还有一条同义条目：「模型判断无需联网：模型判断当前问题不涉及实时信息，可直接使用自身知识回答」。所以「我开了搜索」和「这次会搜索」是两件事。

**C 型的坑在于支持矩阵是按协议拆开的。** 联网搜索页的第三方模型表里，Kimi 系列与 GLM 系列在 `enable_search`（turbo/max 与 agent/agent_max）两列都是「不支持」，只在 Responses / Anthropic 的 `web_search` 列上对特定型号（如 `kimi-k3`、`glm-5.2/5.3`）标「支持」。而 DeepSeek V4 / V4.1 系列在 Chat Completions 的两种策略上都支持。**换模型不换调用代码，是这一型的高发场景。**

**D 型是协议级错配。** 文档把四种调用方式的启用方式列成一张表：DashScope 与 OpenAI 兼容 Chat Completions 用 `enable_search: true`；OpenAI 兼容 Responses 与 Anthropic 兼容则「在 `tools` 中添加 `web_search` 工具」。协议不对，参数名就不对。

## 4. 复现：一条命令看到搜索次数

判据不靠读答案，靠读计数。裸 HTTP 请求（关掉流式，便于一次看全响应）：

```bash
curl -sS "$BASE_URL/chat/completions" \
  -H "Authorization: Bearer $DASHSCOPE_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "qwen4-max",
    "messages": [{"role": "user", "content": "今天杭州西湖的天气和限行"}],
    "enable_search": true,
    "include_tool_usage": true,
    "search_options": {"search_strategy": "max", "forced_search": true}
  }' | jq '{searched: .usage.x_tools.search.count, content: .choices[0].message.content[0:40]}'
```

`include_tool_usage: true` 是前提——不传这个字段，`usage` 里根本不会出现搜索计数（联网搜索页原文：`include_tool_usage` 为 `true` 时「Chat Completions 返回联网搜索用量，通过 `usage.x_tools.search.count` 查看搜索计数」）。

Python SDK 版本，注意 `extra_body` 的位置：

```python
from openai import OpenAI
client = OpenAI(base_url=BASE_URL, api_key=KEY)

r = client.chat.completions.create(
    model="qwen4-max",
    messages=[{"role": "user", "content": "今天杭州西湖的天气和限行"}],
    extra_body={                                  # 关键：不是顶层 kwargs
        "enable_search": True,
        "include_tool_usage": True,
        "search_options": {"search_strategy": "max", "forced_search": True},
    },
)
print(r.usage)   # 里层应有搜索计数；为 0/缺失即未搜索
```

把 `forced_search` 删掉再跑一次，是这轮排查里信息量最大的一步：**同一句提示词，加与不加这个布尔值，计数会从「有时 0」变成「稳定 ≥1」。** 这也正是「提示词优化」被文档列在 `forced_search` 之前的顺序原因——文档先建议改提示词，再建议强制搜索，说明默认路径确实是模型自己判断。

## 5. 反面案例

**反面一：拿 200 当成功。** 这是最贵的一条。搜索是个可选副作用，接口契约里原本就没有「必有搜索」这一项，200 的语义从来没覆盖它。用它做验收，等于用「服务器在线」验收「业务正确」。

**反面二：用答案措辞判断。** 「根据最新公开信息」「截至 2026 年 12 月」这类表述，模型在没有搜索时也会写。判断依据必须是结构化字段，不是自然语言。

**反面三：在 agent 策略下堆参数。** `agent_max` 只返回搜索来源，其它搜索配置不可用。想控制来源站点、时效、垂域搜索，就别选 agent 系列——参数写得再全也不生效，而接口不会报错。

**反面四：把鉴权失败归因成模型不支持。** API Key 按地域绑定，用北京的 Key 去调其它地域的 endpoint 会返回 401 `invalid_api_key`。这类报错容易被读成「这个模型不给用」，然后去换模型——链路诊断成本全花在错的方向上。

## 6. 适用边界

- **只覆盖 Chat Completions 兼容路径。** Responses / Anthropic 走的是 `tools[].web_search`，参数名与语义都不同，本文的判据（`usage.x_tools.search.count`）在那儿不成立。
- **`qwen-long` 明确不支持 `enable_search`。** 拿它做长文摘要时别指望联网。
- **前 2000 次免费不等于免费。** 同主账号共享额度，用完按 3 元/1000 次计。批量跑评测时这条会变成真金白银。
- **`agent` / `agent_max` 的"不可配置"是设计，不是缺省。** 需要精细控制就退回 `turbo` / `max`。
- **本文不证明模型没有联网能力**，只证明「参数没生效」这一类静默失败存在，且可以用计数把它抓出来。

## 7. 一手来源

| 来源 | URL | 抓取时间 | 用途 |
|---|---|---|---|
| 阿里云百炼 · 联网搜索（页面更新时间 2026-12-17 16:58:15） | https://help.aliyun.com/zh/model-studio/web-search | 2026-12-23 | 四种调用方式、策略四档、模型矩阵、计费、include_tool_usage |
| 阿里云百炼 · OpenAI Chat 接口兼容（页面更新时间 2026-12-17 00:55:02） | https://help.aliyun.com/zh/model-studio/compatibility-of-openai-with-dashscope | 2026-12-23 | `enable_search` 默认 False、`extra_body` 写法、跨地域 Key 401 |

与旧文的分工：[AI 网关架构](/posts/2025-03-31-ai-gateway-architecture/)讲的是网关怎么把多个模型收进一个入口，本篇讲入口收下之后参数为什么没生效；[LLM 流式响应工程化](/posts/2026-07-07-llm-streaming-engineering/)讲流式切片与背压，本篇不带流式，只讲判据字段；[LLM 可观测](/posts/2024-12-04-llm-observability/)讲可观测的整体框架，本篇是其中「用量字段」这一格的具体取证；[Prompt 缓存与 TTFT](/posts/2025-07-08-prompt-cache-prefill-ttft/)讲缓存命中与首包时间，与本篇同属「响应里的用量字段能当验收标准」这条线。
