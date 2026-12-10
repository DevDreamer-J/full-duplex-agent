# LoopAgent · 简单全双工 Agent

<p align="center">
  <a href="README.md">简体中文</a> · <a href="README_en.md">English</a>
</p>

一个跑在本地大模型上的**全双工（full-duplex）问答 Agent** 教学示例：模型按 OpenAI function-calling 协议自主循环调用工具，用户在它干活的过程中随时可以插话打断，改口问别的问题；输入端与展示端分离在两个终端窗口里，互不干扰。

全部代码 5 个文件、约 650 行，无框架、无数据库、无网络请求（除调用本地 Ollama），依赖只有一个 `openai` SDK。

英文版见 [README_en.md](./README_en.md)；文中「运行效果」的代码块是程序原始输出，为中文原文。

## 核心特性

| 能力 | 说明 |
| --- | --- |
| 工具调用循环 | 自动执行「模型 → 工具 → 回填结果 → 再问模型」直到产出最终回答 |
| 多工具并发 | 一轮里的多个 `tool_call` 丢进线程池并行执行，结果按真实完成顺序流出 |
| 随时打断 | 等待模型、等待工具两种时机都能被新问题打断，旧任务立刻作废 |
| 协议完整性 | 被打断的工具仍按 `tool_call_id` 回填占位结果，下一轮请求不会因消息缺失报错 |
| 双终端分离 | 当前终端只输入，另一个窗口专门展示过程信息，输出永不穿插输入行 |
| 事件驱动展示 | Agent 只产出结构化事件数据，格式化排版与输出去向全部由展示侧决定 |
| 上下文可见 | 每轮对话结束后把完整历史（含最终回答）以 role 前缀格式打印出来，便于调试 |

## 快速开始

### 1. 准备模型服务

项目通过 Ollama 的 OpenAI 兼容端点调用本地模型，需要先启动服务并拉取模型：

```powershell
ollama serve                                          # 启动服务，监听 localhost:11434
ollama pull modelscope.cn/unsloth/Qwen3.5-4B-GGUF:latest
```

模型名写在 [llms.py](./llms.py) 的 `MODEL` 常量里，换模型改这一处即可。

### 2. 安装依赖

```powershell
conda create -n learning-agent python=3.14 -y   # 本项目使用 conda 环境 learning-agent
conda activate learning-agent
pip install -r requirements.txt
```

`requirements.txt` 由 `pip freeze` 生成，是**全量版本锁定**（Python 3.14.10 / openai 3.66.0 及其全部传递依赖）。若只需要最小声明，直接 `pip install openai` 也可运行。

### 3. 运行

```powershell
python app.py
```

运行后当前终端显示欢迎界面并等待输入，**同时自动弹出一个新的控制台窗口**用于展示 Agent 的全部过程信息。输入 `exit` / `quit` 或按 `Ctrl+C` 结束。

> 非交互模式：当 stdin 是管道或重定向时（`sys.stdin.isatty()` 为假），不弹窗、所有信息直接打在当前终端，方便自动化测试与批量运行：
>
> ```powershell
> "北京天气如何？`nexit" | python app.py
> ```

### 4. 单文件调试

每个文件都可独立运行，用于分层验证：

```powershell
python tools.py       # 只测工具本身（各 sleep 10 秒）
python llms.py        # 只测模型是否会发起工具调用
python loop_agent.py  # 只测 Agent 循环，直接打印原始事件字典（不经过格式化）
```

## 目录结构

| 文件 | 行数 | 职责 |
| --- | --- | --- |
| `app.py` | 242 | **入口 + 格式化展示 + 展示进程管理**：读用户输入、渲染四类事件、维护 viewer 子进程与输出通道 |
| `loop_agent.py` | 227 | **Agent 主循环**：function-calling 循环、工具并发、打断吸收；只产出原始事件数据，不含任何文案排版 |
| `llms.py` | 79 | **模型调用封装**：Ollama 客户端、`ChatMessage` / `ToolSchema` 类型、`chat()`（只重试空输出） |
| `tools.py` | 69 | **工具三件套同一处维护**：工具函数、注册给模型的 `TOOLS` schema、本地调用的 `FUNC_MAP` |
| `viewer.py` | 29 | **展示进程**：从 stdin 逐行读 JSON 文本块并原样打印，不做任何格式判断 |

依赖方向严格单向，无循环导入：`tools → llms → loop_agent → app`（`tools.py` 只在 `TYPE_CHECKING` 下引用 `llms.ToolSchema`，运行时不导入）。

## 架构

### 进程与线程

```mermaid
flowchart LR
    subgraph P["app.py 主进程"]
        direction TB
        M["主线程<br/>chat_loop: input 读问题"]
        A["agent 线程<br/>agent_worker: run_agent 循环"]
        R["printer 线程<br/>show_event 格式化 + emit 投递"]
        Q1[("questions 队列")]
        Q2[("answers 队列")]
        TP["工具线程池<br/>ThreadPoolExecutor x8"]
        M -->|put 问题| Q1
        Q1 -->|get| A
        A -->|put 事件| Q2
        Q2 -->|get| R
        A -->|并发执行工具| TP
    end
    V["viewer.py 子进程<br/>新控制台窗口"]
    R -->|"stdin 管道<br/>一行一条 JSON"| V
    O["Ollama 服务<br/>localhost:11434"]
    A -->|"chat 请求"| O
```

- **主线程**：只做 `input()` 和入队，不参与任何计算，因此用户随时能敲新问题。
- **agent 线程**：`while True: run_agent(...)`，一个问题跑完自动取下一个。
- **printer 线程**：把事件排队格式化后投递，保证「一个事件 → 一块文本 → 一次写入」的原子性。
- **viewer 子进程**：`Popen(..., stdin=PIPE, creationflags=CREATE_NEW_CONSOLE)`——Windows 上新控制台与管道不冲突，子进程从管道读数据、输出到自己的窗口。

### 两条输出通道

| 通道 | 函数 | 去向 | 用途 |
| --- | --- | --- | --- |
| 本地提示 | `notice(text)` | 只写当前终端 | 欢迎界面 |
| Agent 信息 | `emit(text)` | 只投展示窗口（非交互时回退本终端） | 四类事件、完成提示 |

投递协议是**一行一条 JSON**（`json.dumps(text, ensure_ascii=False) + "\n"`）。因为展示内容本身含真实换行，裸文本会破坏分帧，必须由 JSON 承载。

### 事件协议

`loop_agent.py` 只向 `answers` 队列产出四类 `TypedDict` 事件，联合别名 `AgentEvent = RoundEvent | ResultEvent | InterruptEvent | ContextEvent`：

| 事件类型 | 字段 | 产生时机 | 渲染结果（app.py） |
| --- | --- | --- | --- |
| `RoundEvent` | `turn` / `content` / `tool_calls` | 每轮模型返回后 | `[Agent]:` + `🌟第N轮调用llm：`、`🤖llm回复：`、`🔨工具调用：` |
| `ResultEvent` | `turn` / `tool_results` | 每个工具跑完即发一条；被打断的合并一条发作废 | `[Agent]:` + `🧧tool_results：` + 每工具一行 |
| `InterruptEvent` | `interrupt` | 吸收用户新问题进上下文时 | `[Agent]:` + `(收到新问题，已打断旧任务)` |
| `ContextEvent` | `messages` | 本次对话完成、最终回答已写回历史后 | 首尾说明行 + `[agent历史上下文]：` 逐条 role 渲染（**不加 `[Agent]:` 前缀**） |

排版细节（均为固定约定）：工具名与 `🔨工具调用：` 同行、多个工具用中文顿号 `、` 分隔、同一工具的多个参数用英文逗号且无空格、`[Agent]:` 独占一行以保证整块原子输出。

### 打断是怎么实现的

Python 无法强杀线程，因此采用**等待侧放弃 + 占位回填**：

1. **轮次边界**：每轮 `while` 开头调用闭包 `absorb()`——若 `questions` 队列非空，取走新问题，往上下文追加一条 system 提示（「取消回答之前的问题，只回答下面的新问题」）和新的 user 消息，并输出打断事件。
2. **工具执行阶段**：`_run_tools()` 用 `wait(futures, timeout=0.2, return_when=FIRST_COMPLETED)` 轮询，而不是死等全部工具。一旦某个等待周期里没有工具完成、且问题队列非空，就判定打断：`shutdown(wait=False, cancel_futures=True)` 放弃接收剩余结果，未完成的工具展示为 `(用户已打断，工具结果作废)`。
3. **协议不破**：本轮 assistant 的 `tool_calls` 消息保留在历史里，随后**每个** `tool_call_id` 都回填一条 `role="tool"` 消息——已完成的填真实结果，作废的填 `TOOL_ABANDONED` 占位串。少了任何一条，下一轮请求在严格校验的 OpenAI 兼容服务上就会报错。

### 收尾顺序

`chat_loop()` 退出时依次 `questions.join()`（等剩余问题处理完）→ `answers.join()`（等事件全部投递完）→ `close_viewer()`。

`close_viewer()` 的顺序是「写结束标记 → flush → **关闭 stdin** → `wait(3)`」：管道若只留给解释器收尾去关，在写端已处于错误状态时 Windows 会抛 `OSError[Errno 22]`，表现为 `Exception ignored while finalizing file`。同理，`emit()` 发现旧窗口已退出或写入失败时，也先显式关闭管道再换进程。关闭写端本身还会给 viewer 送 EOF，与 `__EXIT__` 标记互为双保险。

## 运行效果（真实输出）

以下是本机实跑采集的输出。主终端只有欢迎界面和 `[You]` 输入行，其余全部出现在展示窗口中。

**场景 A：单问题正常收尾**

```text
==========LoopAgent 全双工助手==========
我是一个全双工助手，可以帮助你查询城市天气和当前时间，请问有什么可以帮助你吗？
提示：
1、输入问题后回车即可，agent 在后台线程运行
2、处理中可随时输入新问题，新问题会打断旧任务
3、本终端只负责输入
4、运行过程与回答见新弹出的窗口，输入 exit / quit 结束对话

[You] 北京天气如何？
```

展示窗口：

```text
===agent 展示窗口（本窗口只负责显示，输入请在原终端进行）===
[Agent]:
🌟第1轮调用llm：
🤖llm回复：(无文本)
🔨工具调用：get_weather(北京)
[Agent]:
🧧tool_results：
get_weather(北京) -> 北京：雨
[Agent]:
🌟第2轮调用llm：
🤖llm回复：北京现在有雨。
🔨工具调用：无
===本次对话已完成，下面是agent上下文历史信息，调试使用===
[agent历史上下文]：
system:你是一个助手，需要天气或时间信息时调用对应工具，用中文回答。
user:北京天气如何？
assistant:（当前消息为空）
tool_calls:get_weather(北京)
tool_results:get_weather(北京)=>北京：雨
assistant:北京现在有雨。
===上下文历史信息全部输出完毕===
```

**场景 B：工具执行阶段被新问题打断**（第 1 问的 `get_weather` 才跑了 6 秒，第 2 问就进来了）

```text
[Agent]:
🌟第1轮调用llm
🤖llm回复：(无文本)
🔨工具调用：get_weather(上海)
[Agent]:
🧧tool_results：
get_weather(上海) -> (用户已打断，工具结果作废)
[Agent]:
(收到新问题，已打断旧任务)
[Agent]:
🌟第2轮调用llm
🤖llm回复：(无文本)
🔨工具调用：get_current_time()
[Agent]:
🧧tool_results：
get_current_time() -> 2026年12月10日17时36分37秒
[Agent]:
🌟第3轮调用llm
🤖llm回复：现在的时间是2026年12月10日17时36分37秒。
🔨工具调用：无
===本次对话已完成，下面是agent上下文历史信息，调试使用===
[agent历史上下文]：
system:你是一个助手，需要天气或时间信息时调用对应工具，用中文回答。
user:上海天气怎么样？
assistant:（当前消息为空）
tool_calls:get_weather(上海)
tool_results:get_weather(上海)=>(用户已打断，工具结果作废)
system:用户打断了对话，取消回答之前的问题，只回答下面的新问题。
user:现在几点了？
assistant:（当前消息为空）
tool_calls:get_current_time()
tool_results:get_current_time()=>2026年12月10日17时36分37秒
assistant:现在的时间是2026年12月10日17时36分37秒。
===上下文历史信息全部输出完毕===
```

## 扩展指南

**新增一个工具**——只改 `tools.py` 一个文件（写函数、加 `TOOLS` schema、加 `FUNC_MAP` 映射，三者的 `name` 必须一致），并按需在 `SYSTEM_PROMPT` 里提示模型何时使用。

**新增一类事件**——两处改动：在 `loop_agent.py` 定义 `TypedDict` 并并入 `AgentEvent` 联合；在 `app.py` 的 `show_event()` 加一个分支。分支判断用「成员测试」收窄类型，`if "messages" in ev` **必须放在最前**，否则会被带 `turn` 的其他分支抢先命中。

**换模型服务**——改 `llms.py` 的 `base_url` / `api_key` / `MODEL`；`extra_body` 里的 `reasoning.effort="none"` 是关闭该模型思考模式的参数，换服务时可能无效需要调整。

## 已知限制

- **上下文不跨任务**：`run_agent()` 每次调用都重建 `messages`，处理完一个问题即丢弃历史，没有跨问题的长期记忆；只有打断时新问题会拼进同一份上下文。
- **模型空输出靠无限重试**：带 `tools` 请求时该模型约 1/3 概率返回「既无文本也无工具调用」的空消息，`chat()` 会直接重试直到成功；连接类异常则不做捕获、原样抛出。若重试提示行被注释掉，卡住时不会有任何线索。
- **被打断的工具线程仍会跑完**：`ThreadPoolExecutor` 的 worker 不是守护线程，进程退出时最坏要多等一个工具的执行时长（本项目 10 秒）。
- **工具是模拟数据**：`get_weather` 从固定集合里随机取值，`SLEEP_TIME = 10` 秒的延时专门用来观察并发与打断时序。
- **新窗口是 Windows 特性**：`CREATE_NEW_CONSOLE` 通过 `getattr` 兜底，其他平台不会弹窗、直接打在当前终端。
- **展示窗口可以随时被关掉**：`emit()` 检测到断线会自动重开一个窗口继续输出；连续两次投递失败则丢弃该块，绝不让展示通道的问题拖垮 agent 线程。
- **上下文长度固定 8k**：`options.num_ctx = 8192`，长对话需要自行调整或做历史裁剪。

## 许可

本项目以 [MIT License](./LICENSE) 开源，可自由用于学习、修改与再分发。
