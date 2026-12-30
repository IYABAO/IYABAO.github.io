---
title: "SSE 断开 0.8 秒丢 16 条：续传的三关"
date: 2026-12-30T21:05:00+08:00
draft: false
slug: "2026-12-30-sse-resume-three-gates"
tags: ["SSE", "流式", "协议", "Go", "工程实践"]
categories: ["技术"]
description: "断开 800 毫秒、源每 50 毫秒发一条，就是 16 条永久丢失。Last-Event-ID 只是浏览器在重连时替你带的一个游标，能不能续上取决于三关：id 是游标而不是计数器、服务端真的按游标回放、回放窗口有租约。三组实测：缺口 0 / 16、重复 1。"
sources:
  - https://html.spec.whatwg.org/multipage/server-sent-events.html
  - https://github.com/whatwg/html/issues/7363
  - https://developer.mozilla.org/en-US/docs/Web/API/EventSource
---

> **一句话结论**：SSE 的续传不是「浏览器白送」。`Last-Event-ID` 只做了三件事里最轻的一件——重连时把上一条的 `id` 塞进请求头。服务端不回放、`id` 不可比较、回放窗口已过期，任一处塌掉，断流就是永久丢数据。本次实测：断开 0.8 秒、源每 50 毫秒一条，丢 16 条，重连后一条都补不回来。

> **和本站旧文的差异**：《SSE vs WebSocket：AI 流式场景怎么选》（2025-01）在对比表里只写了一行「EventSource 原生自动重连 + Last-Event-ID 断点续传」，把续传当成白送；《LLM 流式响应的工程化》（2026-07）在重连小节只写了一句「携带已收到的 index」。本篇把这一句拆成三关，给的是可复跑的缺口条数，不是形容词。

## 一、现象：断 0.8 秒，16 条不见了

服务端按 `id: 1`、`id: 2`… 每 50 毫秒发一条，客户端收到第 12 条后被拔线（模拟 network error、网关 60 秒空转超时、用户切后台被系统回收 socket），800 毫秒后重连。

800 ÷ 50 = 16。**这 16 条在断线期间被产生并丢掉。** 三种实现，三种结果：

| 场景 | 断点 id | 断线期产生 | 重连首条 id | 缺口 | 重复 |
|---|---|---|---|---|---|
| A 服务端认游标 + 客户端带 `Last-Event-ID` | 12 | 16 | 13 | **0** | 0 |
| B 服务端忽略游标（头照带，服务端装看不见） | 12 | 16 | 29 | **16** | 0 |
| C 服务端认游标，客户端自己传 `since=游标-1` | 12 | 15–16 | 12 | 0 | **1** |

第三行 C 的「断线期产生」会在 15 与 16 之间跳：断线与重连两个时间戳不严格对齐，差一条，缺口与重复数不受影响。

**B 是最常见的线上形态**，也是最难自证的一种：客户端带着合法的 `Last-Event-ID`，服务端 200、`Content-Type` 正确、事件在流，前端画面上「重连成功」，只是中间十六条业务事件永远没来过。它不报错，只让数据少一截。

## 二、数据：四个可自己核的口径

| 事实 | 值 | 怎么核 |
|---|---|---|
| 断线窗口内产生的条数 | 800 ms ÷ 50 ms = 16 条 | 纯算术；把实验里的 `sleep(0.8)` 改成 `1.6`，应得 32 |
| 三组缺口 | 0 / 16 / 1 条 | 跑本篇第四节那段代码，本机回环即可 |
| 重连间隔默认值 | 「implementation-defined，大概几秒量级」（规范原文） | 规范 §9.2.2 对 `EventSource` 对象的定义段 |
| `retry:` 可覆盖重连间隔 | 纯 ASCII 数字时按十进制整数解释，单位毫秒 | 规范 §9.2.6「process the field」表中 `retry` 一行 |
| HTTP/1.1 同域 SSE 连接上限 | 6 条（per browser + per domain），Chrome、Firefox 均标 Won't fix | MDN `EventSource` 页 Warning 段，附 crbug 275955 / bugzil.la 906896 |
| HTTP/2 下并发流上限 | 默认 100 | 同上 |

## 三、分型：续传要过的三关

| 关 | 名字 | 谁负责 | 塌掉的表现 | 规范里有没有兜底 |
|---|---|---|---|---|
| 1 | 序号空间 | 服务端定 `id` | `id` 不可比较 → 客户端算不出「我缺哪几条」，只能全量重放或认命 | 只规定形态（任意 UTF-8，不含 NUL / LF / CR），不规定语义 |
| 2 | 游标传递 | 浏览器 + 你的网关 | 头被网关剥掉、或被空 `id` 清空，服务端根本收不到游标 | 规范只管「设置/删除」这两个动作，丢了不报错 |
| 3 | 回放与租约 | 服务端 | 窗口过期，静默从实时位置续，客户端以为无缝 | **没有兜底**，这是纯业务账 |

三关里只有第 2 关是规范替你办的，而且只办了一半。第 1 关和第三关都得自己想清楚。

**第 2 关的四个坑点，逐条对规范原文：**

1. `Last-Event-ID` 只在**重连**时发；首次请求没有这根头。所以服务端不能拿「头不存在」当异常。
2. `id` 为空值时**清空** last event ID，于是重连时**不带**这根头。规范示例原话：「this time with no value, which resets the last event ID to the empty string（meaning no `Last-Event-ID` header will be sent in the event of a reconnection being attempted）」。
3. `id` buffer 不清空：一条没有 `id` 的事件会继承上一条的 id。「The buffer does not get reset」——所以「只在关键事件上打 id」是可以的，但别指望没打 id 的事件能成为断点。
4. JS 读不到它。规范：`readyState`、`reconnection time`、`last event ID string`「Apart from url these are not currently exposed on the `EventSource` object」。**这意味着用 POST + `fetch` 自己读流（LLM 网关的常规做法）时，浏览器不会替你带任何游标**，`Last-Event-ID` 这根头压根不存在，游标要你自己发。

## 四、复现：80 行跑出上面三组数字

单文件、标准库、无第三方依赖，Python 3.12 实测。保存为 `lab.py`，`python lab.py`。

```python
# SSE 断流续传最小实验台：每个场景一套全新的源 + 服务端，三组数字可比
import http.client, threading, time, re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

SRC, WINDOW = {"n": 0, "buf": {}}, 200
LIVE = {"port": None}


def source():
    while True:
        time.sleep(0.05)                     # 50ms 一条
        SRC["n"] += 1
        SRC["buf"][SRC["n"]] = SRC["n"]
        for k in [k for k in SRC["buf"] if k < SRC["n"] - WINDOW]:
            SRC["buf"].pop(k, None)


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_GET(self):
        q = parse_qs(urlparse(self.path).query)
        mode = q.get("mode", ["honor"])[0]
        cursor = None
        if mode == "honor":                  # 认游标
            h = (self.headers.get("Last-Event-ID") or "").strip()
            if h.isdigit():
                cursor = int(h)
            if "since" in q:
                cursor = int(q["since"][0])
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        nxt = cursor + 1 if cursor is not None else SRC["n"] + 1
        try:
            while nxt <= SRC["n"] + 400:
                high = SRC["n"]
                while nxt <= high:
                    body = f"id: {nxt}\ndata: {{\"seq\":{nxt}}}\n\n".encode()
                    self.wfile.write(f"{len(body):x}\r\n".encode() + body + b"\r\n")
                    self.wfile.flush()
                    nxt += 1
                time.sleep(0.05)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass


def read_until(target, headers=None, path="/stream?mode=honor"):
    c = http.client.HTTPConnection("127.0.0.1", LIVE["port"], timeout=10)
    c.putrequest("GET", path)
    for k, v in (headers or {}).items():
        c.putheader(k, v)
    c.endheaders()
    r = c.getresponse()
    ids, buf = [], b""
    while not ids or ids[-1] < target:
        ch = r.read(1)
        if not ch:
            break
        buf += ch
        while b"\n\n" in buf:
            block, buf = buf.split(b"\n\n", 1)
            m = re.search(rb"^id: (\d+)$", block, re.M)
            if m:
                ids.append(int(m.group(1)))
    c.sock.close()
    c.close()
    return ids


def scenario(label, mode, header=False, since=False):
    SRC["n"], SRC["buf"] = 0, {}
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    srv.handle_error = lambda *a: None
    LIVE["port"] = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    time.sleep(0.4)
    first = read_until(12, path=f"/stream?mode={mode}")
    cut = first[-1]
    time.sleep(0.8)                          # 断线窗口：改这里看线性关系
    emitted = SRC["n"] - cut
    if header:
        second = read_until(SRC["n"] + 8, {"Last-Event-ID": str(cut)}, path=f"/stream?mode={mode}")
    elif since:
        second = read_until(SRC["n"] + 8, path=f"/stream?mode={mode}&since={cut - 1}")
    else:
        second = read_until(SRC["n"] + 8, path=f"/stream?mode={mode}")
    got = first + second
    gap = [i for i in range(cut + 1, second[0])] if second else []
    print(f"{label:<14} 断点={cut:<3} 断线期新发={emitted:<3} "
          f"重连首条={second[0]:<4} 缺口={len(gap):<3} 重复={len(got) - len(set(got))}")
    srv.shutdown()


if __name__ == "__main__":
    threading.Thread(target=source, daemon=True).start()
    scenario("A 认游标", "honor", header=True)
    scenario("B 丢游标", "ignore", header=True)
    scenario("C 游标差一", "honor", since=True)
```

本机输出（2026-12-30，Windows，Python 3.12.10，单机回环）：

```text
A 认游标       断点=12  断线期新发=16  重连首条=13   缺口=0   重复=0
B 丢游标       断点=12  断线期新发=16  重连首条=29   缺口=16  重复=0
C 游标差一     断点=12  断线期新发=16  重连首条=12   缺口=0   重复=1
```

把 `sleep(0.8)` 改成 `1.6`，A 组仍 0、B 组应得 32——缺口条数与断线时长严格线性，这条是读者最容易自己验的。

## 五、反面案例：五种「看起来对」的写法

**1. 拿时间戳当 `id`。** `id: 1703921234`。合规，但你的服务端无法回答「1703921234 之后还有哪几条」——除非你还维护了时间戳到序号的索引。`id` 的语义是游标，不是时间戳；时间戳在事件速率不均时会产生无法闭合的区间。

**2. `from = last` 少加一。** 客户端传 `since=12`，服务端从 12 开始发，第 12 条被重放一次（实测 C 的重复 1）。厚道的客户端能做幂等去重，但如果你在客户端直接用「收到即入库」，这就是一条重复的业务事件。

**3. `Content-Type` 被中间层改成 `text/plain`。** 规范：`status` 不是 200、或 `Content-Type` 不是 `text/event-stream`，就 **fail the connection**；而「Once the user agent has failed the connection, it does not attempt to reconnect」。结果是：**不重连、不重试、`readyState` 直接 CLOSED**。这比断流更难查——断流至少有 `error` 事件，这个只有一次静默死亡。Nginx 的 `default_type`、某些 WAF 的响应重写都能干这事。

**4. 用 `204` 表示「暂时没有新事件」。** 规范里 `204 No Content` 的语义是「**别再连了**」——「a client can be told to stop reconnecting using the HTTP 204 No Content response code」。想表达「暂时没事」只有一条路：发注释行 `: keepalive` 或 `retry:`，让连接保持。

**5. 用「看到 data 就算收到」当 ack。** 规范：流结束时如果正好停在一条事件中间，「the incomplete event is not dispatched」。也就是说最后半条会被丢掉。所以游标要按「已完整解析的事件」推进，不能按「已读到的字节」推进。

## 六、适用边界

**LLM 逐字流不需要这套东西。** 用户看到的是打字机效果，丢三五个 token 的体验损失远小于维护回放缓冲的复杂度，重生成一次更便宜。真正需要续传的是「事件有业务语义且不可重放」的场景：订单状态流转、任务进度、多端同步、计费事件。

**回放窗口 = 你能容忍的最长断网 × 事件速率。** 100 条窗口、每秒 50 条事件，只兜得住 2 秒。超过窗口必须显式告知客户端「你漏了 N 条」，用一个专门的 `event: gap` 发出去，而不是静默跳到实时——静默跳变是 B 场景的温和版，一样让人以为没丢。

**SSE 的缓冲不是消息队列。** 进程重启、滚动发布、跨实例调度都会把内存里的窗口清零。要跨重启的强保证，请用 Kafka / NATS / Redis Stream 做事件源，SSE 只当传输层。

**多标签页要注意连接数。** HTTP/1.1 下同域 6 条硬上限（MDN 标注 Chrome、Firefox 均 Won't fix），开第七个标签时 EventSource 会直接挂住；HTTP/2 默认 100 条并发流，超额同样会排队。

**规范不保证 `id` 的唯一性与单调性**，那是你的约定。它也明确规定值域只是「任何不含 NUL / LF / CR 的 UTF-8 字符串」——whatwg/html#7363 还在讨论要不要顺手把首尾空白剥掉。别在 `id` 里塞带空格的 JSON。

## 七、一手来源

| 来源 | 用途 | 抓取时间 |
|---|---|---|
| [WHATWG HTML Standard §9.2 Server-sent events](https://html.spec.whatwg.org/multipage/server-sent-events.html) | `id` / `retry` / `Last-Event-ID` 语义、fail the connection、`204` 停止重连、半条事件丢弃、缓冲警示 | 2026-12-30 |
| [whatwg/html issue #7363 Last-Event-ID value space follow-up](https://github.com/whatwg/html/issues/7363) | 值域仍待收紧（#689 定成「实际上可以是任何头值」，首尾 OWS 未处理） | 2026-12-30 |
| [MDN EventSource](https://developer.mozilla.org/en-US/docs/Web/API/EventSource) | HTTP/1.1 同域 6 条连接上限（crbug 275955 / bugzil.la 906896）、HTTP/2 默认 100 并发流 | 2026-12-30 |

相关旧文：[SSE vs WebSocket：AI 流式场景怎么选](/posts/2025-01-15-sse-vs-websocket/)（选型）、[LLM 流式响应的工程化](/posts/2026-07-07-llm-streaming-engineering/)（心跳、背压、取消）、[联网搜索开了却 0 次检索](/posts/2026-12-23-enable-search-soft-fail/)（同为「200 不等于生效」的取证思路）、[Go 里做中文 RAG 分块](/posts/2026-12-28-go-rag-chunking-for-chinese/)（流式上游的数据形态）。

> **关键假设与未验证项**：① 本实验用 Python 标准库模拟客户端，验证的是**协议层语义**，不是浏览器 `EventSource` 的真实重连时序——规范只写「几秒量级、实现定义」，各家浏览器实测值我没有逐家跑，文中未给出具体浏览器默认重连毫秒数。② 三组数字里的「断线期新发」受线程调度抖动影响 ±1 条，缺口与重复数不受影响。③ 第 5 节第 3 条的「Nginx `default_type` 覆盖」是从规范推论出的机制，本轮未搭 Nginx 实测响应头改写；读者若要在自己的网关上确认，用 `curl -i -N` 看首包 `Content-Type` 即可。
