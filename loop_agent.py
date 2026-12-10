"""简单 loop agent：自动执行工具调用循环，返回最终回答

本文件只负责产出原始事件（RoundEvent / ResultEvent / InterruptEvent / ContextEvent），不做任何文案与排版；
格式化展示由 app.py 负责。
"""

import json
import queue
import threading
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from typing import TypedDict

from openai.types.chat import ChatCompletionMessage, ChatCompletionMessageToolCall

from llms import ChatMessage, chat
from tools import FUNC_MAP, TOOLS


class ToolCallInfo(TypedDict):
    """模型单次工具调用的信息"""

    name: str  # 工具名
    arguments: str  # 参数 JSON 串，如 '{"city":"北京"}'


class RoundEvent(TypedDict):
    """run_agent 每轮向 answer_queue 输出一件事件"""

    turn: int  # 第几轮循环（1 起）
    content: str  # llm 文本回复，无文本时为空串
    tool_calls: list[ToolCallInfo]  # 本轮工具调用，无调用时为空列表


class ToolResultInfo(TypedDict):
    """单个工具的执行结果"""

    name: str  # 工具名
    arguments: str  # 参数 JSON 串，展示时与调用行对齐
    result: str  # 工具返回文本，被打断作废时为占位串


class ResultEvent(TypedDict):
    """run_agent 在工具执行完毕（或作废）后输出的一条结果事件"""

    turn: int  # 所属轮次
    tool_results: list[ToolResultInfo]  # 本条携带的工具结果


class InterruptEvent(TypedDict):
    """run_agent 吸收用户打断时输出的一条提示事件"""

    interrupt: bool  # 恒为 True，由展示侧（app.py）据此渲染打断提示


class ContextEvent(TypedDict):
    """run_agent 完成本次全部任务时输出的一条上下文事件"""

    messages: list[ChatMessage]  # 本次对话完整上下文，直接引用不做拷贝与加工（含最终回答）


# answer_queue 里可能出现的四类事件
AgentEvent = RoundEvent | ResultEvent | InterruptEvent | ContextEvent

SYSTEM_PROMPT = "你是一个助手，需要天气或时间信息时调用对应工具，用中文回答。"

# 工具并发执行配置
MAX_TOOL_WORKERS = 8  # 同时执行的工具数上限
TOOL_POLL_INTERVAL = 0.2  # 等工具期间检查新问题的轮询间隔（秒）
TOOL_ABANDONED = "(用户已打断，工具结果作废)"  # 未完成工具的回填占位


def make_result_info(tc: ChatCompletionMessageToolCall, result: str) -> ToolResultInfo:
    """把一次工具调用与其结果整理为结果事件里的单项"""
    return {
        "name": tc.function.name,
        "arguments": tc.function.arguments,
        "result": result,
    }


def _run_tools(
    turn: int,
    calls: list[ChatCompletionMessageToolCall],
    answer_queue: queue.Queue[AgentEvent],
    question_queue: queue.Queue[str],
) -> tuple[dict[str, str], bool]:
    """并发执行一轮工具，每有工具跑完就输出一条结果事件

    等待期间若问题队列出现新问题即打断：放弃接收剩余结果（已开的线程后台跑完，
    未开的直接取消），并把它们展示为作废。返回（按 tool_call_id 归位的结果，是否被打断），
    未完成的工具不进入结果，由调用方回填占位。
    """
    pool = ThreadPoolExecutor(max_workers=MAX_TOOL_WORKERS)
    futures: dict[Future[str], ChatCompletionMessageToolCall] = {
        pool.submit(
            FUNC_MAP[tc.function.name], **json.loads(tc.function.arguments)
        ): tc
        for tc in calls
    }
    results: dict[str, str] = {}
    while futures:
        # 只等“是否有工具跑完”，不把主循环阻塞在慢工具上
        done, _ = wait(
            futures, timeout=TOOL_POLL_INTERVAL, return_when=FIRST_COMPLETED
        )
        for fut in done:
            tc = futures.pop(fut)
            results[tc.id] = fut.result()
            # 工具一跑完就输出结果事件（并发下按真实完成顺序）
            answer_queue.put(
                {"turn": turn, "tool_results": [make_result_info(tc, results[tc.id])]}
            )
        # 没有工具完成的间隙里，才把“队列有新问题”当作打断信号
        if not done and not question_queue.empty():
            pool.shutdown(wait=False, cancel_futures=True)
            # 被丢弃的工具也显式展示为作废
            answer_queue.put(
                {
                    "turn": turn,
                    "tool_results": [
                        make_result_info(tc, TOOL_ABANDONED)
                        for tc in futures.values()
                    ],
                }
            )
            return results, True
    pool.shutdown(wait=True)
    return results, False


def run_agent(
    question_queue: queue.Queue[str],
    answer_queue: queue.Queue[AgentEvent],
) -> ChatCompletionMessage:
    """队列驱动的问答循环：从问题队列取问题，直到模型给出最终回答

    question_queue: 用户问题队列。取出第一个问题开始回答；
        运行中新进入的问题会在循环边界、以及等待工具的期间被吸收为打断，
        让模型放弃旧问题只答新问题。每个问题处理完自行 task_done。
    answer_queue: 向此队列输出四类事件——每轮的（模型回复、工具调用），
        每个工具执行完（或作废）的结果，发生打断时的提示，以及结束时的完整上下文。
    """
    question = question_queue.get()
    messages: list[ChatMessage] = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": question},
    ]

    def absorb() -> None:
        """打断处理：取走队列里的新问题拼入上下文，并向事件队列输出打断提示"""
        if question_queue.empty():
            return
        new_q = question_queue.get()
        question_queue.task_done()  # 保证外部 join() 能正常等待
        messages.append(
            {
                "role": "system",
                "content": "用户打断了对话，取消回答之前的问题，只回答下面的新问题。",
            }
        )
        messages.append({"role": "user", "content": new_q})
        answer_queue.put({"interrupt": True})

    turn = 0
    while True:
        turn += 1
        # 循环开始时检查是否有新问题，有则打断当前任务
        absorb()
        msg = chat(messages, tools=TOOLS)
        # 每轮向结果队列输出：模型回复 + 工具调用
        answer_queue.put(
            {
                "turn": turn,
                "content": msg.content or "",
                "tool_calls": [
                    {"name": tc.function.name, "arguments": tc.function.arguments}
                    for tc in (msg.tool_calls or [])
                ],
            }
        )
        if not msg.tool_calls:
            # 先把最终回答写回历史，让上下文事件包含本次对话的完整闭环
            messages.append({"role": "assistant", "content": msg.content or ""})
            answer_queue.put({"messages": messages})
            question_queue.task_done()  # 本次首问题处理完毕
            return msg
        # 把带 tool_calls 的 assistant 消息加入历史
        messages.append(
            {
                "role": "assistant",
                "content": msg.content or "",
                "tool_calls": msg.tool_calls,
            }
        )
        # 并发执行本轮工具，期间可被打断
        results, interrupted = _run_tools(
            turn, msg.tool_calls, answer_queue, question_queue
        )
        # 协议要求每个 tool_call 都回填：已完成的填结果，作废的填占位
        for tc in msg.tool_calls:
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "content": results.get(tc.id, TOOL_ABANDONED),
                }
            )
        # 工具阶段被打断，立刻把新问题拼入上下文后继续循环
        if interrupted:
            absorb()


if __name__ == "__main__":
    questions: queue.Queue[str] = queue.Queue()
    questions.put("北京天气是什么？现在的时间是什么？")
    answers: queue.Queue[AgentEvent] = queue.Queue()

    def printer() -> None:
        """打印线程：直接输出 run_agent 产出的原始事件（格式化展示属于 app.py）"""
        while True:
            print(answers.get())
            answers.task_done()

    threading.Thread(target=printer, daemon=True).start()
    msg = run_agent(questions, answers)
    answers.join()  # 等最后一轮事件打印完，再输出最终回答
    print("最终回答:", msg.content)
