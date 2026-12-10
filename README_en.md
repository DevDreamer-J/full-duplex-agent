# LoopAgent · A Minimal Full-Duplex Agent

<p align="center">
  <a href="README_en.md">English</a> · <a href="README.md">简体中文</a>
</p>

A teaching-grade **full-duplex Q&A agent** running on a local LLM: the model drives an OpenAI function-calling loop on its own and invokes tools, while the user may interrupt it at any moment and switch to a different question. Input and output live in two separate terminal windows so they never interfere with each other.

The whole project is 5 files / roughly 650 lines: no framework, no database, no network calls except the local Ollama endpoint, and a single dependency — the `openai` SDK.

Chinese version: [README.md](./README.md). The code blocks under "Example runs" are verbatim program output and stay in Chinese.

## Core features

| Capability | Description |
| --- | --- |
| Tool-calling loop | Automatically runs "model → tools → feed results back → ask model again" until a final answer is produced |
| Concurrent tools | All `tool_call`s in one round are dispatched to a thread pool; results stream out in real completion order |
| Interrupt at any time | A new question interrupts the running task whether it is waiting on the model or waiting on tools |
| Protocol integrity | Interrupted tools still get a placeholder result keyed by `tool_call_id`, so the next request never fails on a missing message |
| Two-terminal split | The current terminal only takes input; a second window shows the whole process, so output never corrupts the input line |
| Event-driven rendering | The agent emits structured event data only; formatting and output destination are entirely the viewer side's decision |
| Visible context | After each conversation the full history (including the final answer) is printed with role prefixes, which is handy for debugging |

## Quick start

### 1. Prepare the model service

The project talks to a local model through Ollama's OpenAI-compatible endpoint, so start the server and pull the model first:

```powershell
ollama serve                                          # starts the server on localhost:11434
ollama pull modelscope.cn/unsloth/Qwen3.5-4B-GGUF:latest
```

The model name lives in the `MODEL` constant of [llms.py](./llms.py); change it there and only there.

### 2. Install dependencies

```powershell
conda create -n learning-agent python=3.14 -y   # this project uses the conda env "learning-agent"
conda activate learning-agent
pip install -r requirements.txt
```

`requirements.txt` was produced by `pip freeze` and is a **full pin** (Python 3.14.10 / openai 3.66.0 plus every transitive dependency). A minimal `pip install openai` is enough to run it as well.

### 3. Run

```powershell
python app.py
```

The current terminal shows the welcome banner and waits for input, while **a new console window opens automatically** to display everything the agent produces. Type `exit` / `quit`, or press `Ctrl+C`, to leave.

> Non-interactive mode: when stdin is a pipe or a redirect (`sys.stdin.isatty()` is false), no window is opened and all information goes to the current terminal — useful for automated tests and batch runs:
>
> ```powershell
> "北京天气如何？`nexit" | python app.py
> ```

### 4. Debugging a single file

Every file can be run on its own to test one layer at a time:

```powershell
python tools.py       # tools only (each sleeps 10 seconds)
python llms.py        # model only: does it decide to call a tool?
python loop_agent.py  # agent loop only, printing raw event dicts without any formatting
```

## Layout

| File | Lines | Responsibility |
| --- | --- | --- |
| `app.py` | 242 | **Entry point + rendering + viewer process management**: reads user input, renders the four event types, owns the output channel and the viewer subprocess |
| `loop_agent.py` | 227 | **Agent main loop**: function-calling loop, tool concurrency, interrupt absorption; emits raw event data only, no copy or layout at all |
| `llms.py` | 79 | **Model access**: Ollama client, `ChatMessage` / `ToolSchema` types, `chat()` (retries empty output only) |
| `tools.py` | 69 | **Tool registry in one place**: the tool functions, the `TOOLS` schema shown to the model, and the `FUNC_MAP` used for local dispatch |
| `viewer.py` | 29 | **Viewer process**: reads one JSON text block per line from stdin and prints it verbatim, with no formatting logic |

Imports are strictly one-directional and free of cycles: `tools → llms → loop_agent → app` (`tools.py` references `llms.ToolSchema` under `TYPE_CHECKING` only, so nothing is imported at runtime).

## Architecture

### Processes and threads

```mermaid
flowchart LR
    subgraph P["app.py main process"]
        direction TB
        M["main thread<br/>chat_loop: input() reads questions"]
        A["agent thread<br/>agent_worker: run_agent loop"]
        R["printer thread<br/>show_event renders, emit dispatches"]
        Q1[("questions queue")]
        Q2[("answers queue")]
        TP["tool thread pool<br/>ThreadPoolExecutor x8"]
        M -->|"put question"| Q1
        Q1 -->|get| A
        A -->|"put event"| Q2
        Q2 -->|get| R
        A -->|"run tools concurrently"| TP
    end
    V["viewer.py subprocess<br/>new console window"]
    R -->|"stdin pipe<br/>one JSON per line"| V
    O["Ollama service<br/>localhost:11434"]
    A -->|"chat request"| O
```

- **Main thread**: only `input()` plus enqueueing, so the user can type a new question at any instant.
- **Agent thread**: `while True: run_agent(...)` — as soon as one question finishes it picks up the next.
- **Printer thread**: formats each event and dispatches it, guaranteeing "one event → one text block → one write" atomicity.
- **Viewer subprocess**: `Popen(..., stdin=PIPE, creationflags=CREATE_NEW_CONSOLE)` — on Windows a new console and a pipe do not conflict, so the child reads from the pipe while writing to its own window.

### Two output channels

| Channel | Function | Destination | Used for |
| --- | --- | --- | --- |
| Local notice | `notice(text)` | current terminal only | welcome banner |
| Agent output | `emit(text)` | viewer window only (falls back to the current terminal when non-interactive) | the four event types |

The wire format is **one JSON value per line** (`json.dumps(text, ensure_ascii=False) + "\n"`). Rendered blocks contain real newlines, so raw text lines would break framing and JSON has to carry them.

### Event protocol

`loop_agent.py` pushes four kinds of `TypedDict` events onto the `answers` queue, joined by the alias `AgentEvent = RoundEvent | ResultEvent | InterruptEvent | ContextEvent`:

| Event | Fields | Emitted when | Rendered as (app.py) |
| --- | --- | --- | --- |
| `RoundEvent` | `turn` / `content` / `tool_calls` | after every model round | `[Agent]:` then `🌟第N轮调用llm：`, `🤖llm回复：`, `🔨工具调用：` |
| `ResultEvent` | `turn` / `tool_results` | one event per finished tool; abandoned ones merged into a single event | `[Agent]:` then `🧧tool_results：` plus one line per tool |
| `InterruptEvent` | `interrupt` | when a new user question is merged into the context | `[Agent]:` then `(收到新问题，已打断旧任务)` |
| `ContextEvent` | `messages` | conversation finished and the final answer has been appended to history | header/footer notes plus `[agent历史上下文]：` rendered per message (this block carries **no `[Agent]:` prefix**) |

Layout rules are fixed conventions: the tool name shares a line with `🔨工具调用：`, multiple tools are separated by the Chinese enumeration comma `、`, multiple arguments of one tool use plain commas without spaces, and `[Agent]:` occupies its own line so a block is emitted atomically.

### How interruption works

Python cannot kill a thread, so the design is **abandon on the waiting side + backfill placeholders**:

1. **Round boundary**: at the top of every iteration the closure `absorb()` checks the queue. If a new question arrived, it is taken out, a system message ("cancel the previous question, answer only the new one below") plus the new user message are appended to the context, and an interrupt event is emitted.
2. **Tool phase**: `_run_tools()` polls with `wait(futures, timeout=0.2, return_when=FIRST_COMPLETED)` instead of blocking until everything finishes. If one poll interval yields no completed tool while the question queue is non-empty, the round is considered interrupted: `shutdown(wait=False, cancel_futures=True)` stops collecting results, and the unfinished tools are displayed as `(用户已打断，工具结果作废)`.
3. **Protocol stays valid**: the assistant message carrying `tool_calls` remains in history, and **every** `tool_call_id` gets a matching `role="tool"` message — real results for finished tools, `TOOL_ABANDONED` for the rest. Drop a single one and the next request fails on services that validate the message sequence.

### Shutdown order

On exit `chat_loop()` runs `questions.join()` (finish queued questions) → `answers.join()` (flush all events) → `close_viewer()`.

`close_viewer()` follows the order "write the exit marker → flush → **close stdin** → `wait(3)`". Leaving the pipe to interpreter finalization raises `OSError[Errno 22]` on Windows once the write side is in an error state, which surfaces as `Exception ignored while finalizing file`. For the same reason `emit()` closes the pipe before replacing a dead viewer process. Closing the write end also delivers EOF to the viewer, which doubles as a fallback for the `__EXIT__` marker.

## Example runs

Captured on a real machine. The main terminal only shows the banner and the `[You]` prompt; everything else appears in the viewer window.

**Scenario A — a single question, clean finish**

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

Viewer window:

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

**Scenario B — interrupted while tools were running** (the second question arrives 6 seconds into `get_weather`, which takes 10)

```text
[Agent]:
🌟第1轮调用llm：
🤖llm回复：(无文本)
🔨工具调用：get_weather(上海)
[Agent]:
🧧tool_results：
get_weather(上海) -> (用户已打断，工具结果作废)
[Agent]:
(收到新问题，已打断旧任务)
[Agent]:
🌟第2轮调用llm：
🤖llm回复：(无文本)
🔨工具调用：get_current_time()
[Agent]:
🧧tool_results：
get_current_time() -> 2026年12月10日17时36分37秒
[Agent]:
🌟第3轮调用llm：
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

## Extension guide

**Add a tool** — touch `tools.py` only: write the function, add its `TOOLS` schema, register it in `FUNC_MAP` (the `name` must match in all three places), and mention in `SYSTEM_PROMPT` when the model should use it.

**Add an event type** — two edits: define a `TypedDict` in `loop_agent.py` and extend the `AgentEvent` union, then add a branch in `show_event()` inside `app.py`. Branch selection narrows the union through member tests, and `if "messages" in ev` **must stay first** — otherwise a branch keyed on `turn` would swallow it.

**Switch model provider** — change `base_url` / `api_key` / `MODEL` in `llms.py`. Note that `extra_body` carries `reasoning.effort="none"`, which disables thinking mode for this particular model; another provider may ignore it or need different parameters.

## Known limitations

- **No context across tasks**: `run_agent()` rebuilds `messages` on every call, so history is discarded once a question is answered and unrelated follow-ups share no memory. Only an interrupting question is merged into the same context.
- **Empty model output retries forever**: with `tools` attached this model returns "no text and no tool call" roughly one third of the time, and `chat()` simply retries until it succeeds. Connection-level errors are not caught and propagate as-is. If the retry notice line stays commented out, a stall leaves no clue at all.
- **Interrupted tool threads still run to completion**: `ThreadPoolExecutor` workers are not daemons, so interpreter exit may wait one extra tool duration (10 seconds here).
- **Tools return mock data**: `get_weather` picks randomly from a fixed list, and `SLEEP_TIME = 10` exists purely to make concurrency and interruption observable.
- **New window is Windows-only**: `CREATE_NEW_CONSOLE` is guarded with `getattr`; on other platforms nothing pops up and output stays in the current terminal.
- **The viewer window can be closed at any time**: `emit()` detects the broken pipe and opens a fresh window; if two consecutive dispatches fail the block is dropped, so a display problem can never take the agent thread down with it.
- **Context window is fixed at 8k**: `options.num_ctx = 8192`; long conversations need tuning it or trimming history yourself.

## License

Released under the [MIT License](./LICENSE) — free to study, modify and redistribute.
