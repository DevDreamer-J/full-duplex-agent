"""终端分工：当前终端只负责接收用户问题并展示欢迎界面，agent 信息展示在新终端窗口（viewer.py）

app.py 负责格式化展示（fmt_args / fmt_context / show_event / AGENT_PREFIX），把渲染好的文本块
以「一行一条 JSON」经 stdin 管道投递给 viewer 进程，viewer 只负责原样打印。
当前终端不会收到任何后台输出，因此直接用 input() 读问题即可。
"""

import json
import queue
import subprocess
import sys
import threading
from contextlib import suppress
from pathlib import Path

from llms import ChatMessage
from loop_agent import AgentEvent, run_agent

PROMPT = "[You] "
AGENT_PREFIX = "[Agent]:"  # agent 侧输出统一前缀（独占一行）
CONTEXT_TITLE = "[agent历史上下文]："  # 完整对话历史的块标题
CONTEXT_HEAD = "===本次对话已完成，下面是agent上下文历史信息，调试使用==="  # 历史块前的说明行
CONTEXT_TAIL = "===上下文历史信息全部输出完毕==="  # 历史块后的收尾行
EMPTY_MARK = "（当前消息为空）"  # 某条消息无文本时的占位
VIEWER_PATH = Path(__file__).with_name("viewer.py")
EXIT_MARK = "__EXIT__"  # 与 viewer.py 约定的结束标记

# 欢迎界面：只打印在当前终端，不投递给展示窗口
WELCOME = """
==========LoopAgent 全双工助手==========
我是一个全双工助手，可以帮助你查询城市天气和当前时间，请问有什么可以帮助你吗？
提示：
1、输入问题后回车即可，agent 在后台线程运行
2、处理中可随时输入新问题，新问题会打断旧任务
3、本终端只负责输入
4、运行过程与回答见新弹出的窗口，输入 exit / quit 结束对话
"""

# 问题队列：主线程放入，agent 循环取出
questions: queue.Queue[str] = queue.Queue()
# 回答队列：agent 放入，打印线程取出（轮次 / 工具结果 / 打断提示 / 完整上下文）
answers: queue.Queue[AgentEvent] = queue.Queue()

# 只有在真实终端里才另开窗口；管道/重定向时直接打在本终端，便于自动化测试
INTERACTIVE: bool = sys.stdin.isatty()
viewer: "subprocess.Popen[bytes] | None" = None  # 展示进程，首次输出时惰性启动


def open_viewer() -> "subprocess.Popen[bytes] | None":
    """在新终端窗口启动展示进程，其 stdin 由本进程喂数据；失败返回 None"""
    try:
        return subprocess.Popen(
            [sys.executable, str(VIEWER_PATH)],
            stdin=subprocess.PIPE,
            # 非 Windows 平台没有该常量，退回 0（不开新窗口）
            creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0),
        )
    except OSError:
        return None


def notice(text: str) -> None:
    """只在当前终端打印的信息（欢迎界面、本地提醒），不进入展示窗口"""
    sys.stdout.write(text + "\n")
    sys.stdout.flush()


def start_viewer() -> None:
    """app 一启动就把展示窗口开出来，不等首条输出"""
    global viewer
    if INTERACTIVE and viewer is None:
        viewer = open_viewer()


def emit(text: str) -> None:
    """把整块文本投递给展示窗口；窗口被关掉则自动重开一个再发

    非交互模式（管道/重定向）退回本终端直写。两次投递都失败就丢弃本块，
    绝不让展示通道的问题拖垮 agent 线程。
    """
    global viewer
    if not INTERACTIVE:
        sys.stdout.write("\n" + text + "\n")
        sys.stdout.flush()
        return
    payload = (json.dumps(text, ensure_ascii=False) + "\n").encode("utf-8")
    for _ in range(2):  # 一次失败即重开窗口重试，仍失败则放弃本块
        if viewer is not None and viewer.poll() is not None:
            # 旧窗口已退出：先把管道关掉再换进程，不让错误状态的写端溜到收尾阶段
            if viewer.stdin is not None:
                with suppress(OSError):
                    viewer.stdin.close()
            viewer = None
        if viewer is None:
            viewer = open_viewer()
        stdin = viewer.stdin if viewer is not None else None
        if stdin is None:
            viewer = None
            continue
        try:
            stdin.write(payload)
            stdin.flush()
            return
        except OSError:
            with suppress(OSError):  # 管道已断（多半是窗口被关），关闭动作本身也可能报错
                stdin.close()
            viewer = None  # 下一轮重开


def close_viewer() -> None:
    """退出时送结束标记并关闭管道，让展示窗口自行收尾，避免残留空窗口

    stdin 必须在此处显式关闭：管道一旦写入失败就留在错误状态，交给解释器收尾再关
    会抛 OSError[Errno 22]，即 “Exception ignored while finalizing file” 那条提示。
    """
    global viewer
    if viewer is not None:
        stdin = viewer.stdin
        if stdin is not None:
            with suppress(OSError):  # 窗口可能已被用户关掉，写入失败不影响后续收尾
                stdin.write((json.dumps(EXIT_MARK) + "\n").encode("utf-8"))
                stdin.flush()
            with suppress(OSError):
                stdin.close()  # 关闭写端同时给 viewer 送 EOF，与结束标记互为双保险
        try:
            viewer.wait(timeout=3)
        except (OSError, subprocess.TimeoutExpired):
            with suppress(OSError):  # 进程可能已经自己退出
                viewer.kill()
        viewer = None


def fmt_args(arguments: str) -> str:
    """把工具参数 JSON 串渲染为参数列表文本（只取值，英文逗号无空格分隔）"""
    return ",".join(str(v) for v in json.loads(arguments).values())


def fmt_context(messages: list[ChatMessage]) -> str:
    """把完整对话历史逐条渲染为文本块（本块不使用 [Agent]: 前缀）

    system/user 直接 role:内容；assistant 先内容行再接 tool_calls 行；
    同一轮的连续 tool 结果合并为一行 tool_results:name(args)=>结果、…，
    其中函数名与参数由 tool_call_id 回溯本轮 assistant 的 tool_calls 得到。
    """
    lines: list[str] = []
    call_labels: dict[str, str] = {}  # tool_call_id -> 函数名(参数)
    results: list[str] = []  # 同一轮工具结果缓存，合并成一行

    def flush_results() -> None:
        """把缓存的多个工具结果作为一行写入，遇非 tool 消息或结束时调用"""
        if results:
            lines.append("tool_results:" + "、".join(results))
            results.clear()

    for m in messages:
        role, content = m["role"], m["content"] or EMPTY_MARK
        if role == "tool":
            label = call_labels.get(m.get("tool_call_id") or "", "")
            results.append(f"{label or m.get('tool_call_id')}=>{content}")
            continue
        flush_results()
        lines.append(f"{role}:{content}")
        if role == "assistant" and m.get("tool_calls"):
            labels = [
                f"{tc.function.name}({fmt_args(tc.function.arguments)})"
                for tc in m["tool_calls"]
            ]
            for tc, label in zip(m["tool_calls"], labels):
                call_labels[tc.id] = label
            lines.append("tool_calls:" + "、".join(labels))
    flush_results()
    return CONTEXT_TITLE + "\n" + "\n".join(lines)  # 历史块不加 [Agent]: 前缀，直接以标题开头


def show_event(ev: AgentEvent) -> str:
    """把 loop_agent 产出的原始事件格式化为展示文本（发送方，由 emit 决定去向）

    ev: 含 messages 为本次对话完整上下文，前后各加一行说明与收尾，中间按 [agent历史上下文] 逐条渲染；
        含 interrupt 为打断提示，含 tool_results 为工具结果，
        否则为轮次事件（模型回复 + 工具调用）
    """
    if "messages" in ev:
        # 历史块前告知已进入调试输出区，块后提醒全部打印完毕
        return CONTEXT_HEAD + "\n" + fmt_context(ev["messages"]) + "\n" + CONTEXT_TAIL
    if "interrupt" in ev:
        body = ["(收到新问题，已打断旧任务)"]
    elif "tool_results" in ev:
        body = ["🧧tool_results："] + [
            f"{tr['name']}({fmt_args(tr['arguments'])}) -> {tr['result']}"
            for tr in ev["tool_results"]
        ]
    else:
        body = [
            f"🌟第{ev['turn']}轮调用llm",
            f"🤖llm回复：{ev['content'] or '(无文本)'}",
        ]
        if ev["tool_calls"]:
            calls = [
                f"{tc['name']}({fmt_args(tc['arguments'])})" for tc in ev["tool_calls"]
            ]
            body.append("🔨工具调用：" + "、".join(calls))
        else:
            body.append("🔨工具调用：无")
    return AGENT_PREFIX + "\n" + "\n".join(body)


def printer() -> None:
    """打印线程：逐个取出事件，格式化后投递给展示窗口"""
    while True:
        ev = answers.get()
        emit(show_event(ev))
        answers.task_done()


def agent_worker() -> None:
    """agent 线程：不断运行问答循环（取问题、打断吸收、事件输出均在 run_agent 内部）"""
    while True:
        run_agent(questions, answers)


def chat_loop() -> None:
    """主循环：本终端只读问题并投队列，退出前排空两个队列再关掉展示窗口"""
    try:
        while True:
            text = input(PROMPT).strip()
            if text in ("exit", "quit"):
                break
            if text:
                questions.put(text)  # 不弹本地提示，后台状态一律看展示窗口
    except (EOFError, KeyboardInterrupt):
        pass  # 输入读完或 Ctrl+C 同样走下面的收尾
    questions.join()  # 等 agent 处理完队列里剩余问题
    answers.join()  # 等所有回答投递完毕
    close_viewer()


if __name__ == "__main__":
    start_viewer()
    notice(WELCOME)
    threading.Thread(target=agent_worker, daemon=True).start()
    threading.Thread(target=printer, daemon=True).start()
    chat_loop()
