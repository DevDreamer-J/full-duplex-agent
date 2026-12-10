"""封装本地 Ollama 大模型调用（OpenAI 兼容接口）"""

from typing import Any, Literal, Required, TypedDict

from openai import OpenAI
from openai.types.chat import ChatCompletionMessage

# 本地 Ollama 的 OpenAI 兼容端点，api_key 填任意值即可
client = OpenAI(base_url="http://localhost:11434/v1", api_key="ollama")

MODEL = "modelscope.cn/unsloth/Qwen3.5-4B-GGUF:latest"


class ChatMessage(TypedDict, total=False):
    """单条对话消息。所有消息必带 role/content，其余字段按角色出现：

    role:         system / user / assistant / tool
    content:      文本内容（工具调用轮可为空串）
    tool_calls:   仅 assistant 工具调用轮；SDK 的 ChatCompletionMessageToolCall 对象列表
    tool_call_id: 仅 tool 角色；回填工具结果时对应的调用 id
    """

    role: Required[Literal["system", "user", "assistant", "tool"]]
    content: Required[str]
    tool_calls: list[Any]
    tool_call_id: str


class ToolFunction(TypedDict):
    """工具定义的 function 字段"""

    name: str  # 工具名，需与 FUNC_MAP 键一致
    description: str  # 给模型看的工具说明
    parameters: dict[str, Any]  # 输入参数的 JSON Schema（结构开放，不逐字段固化）


class ToolSchema(TypedDict):
    """OpenAI function-calling 格式的单条工具定义"""

    type: Literal["function"]
    function: ToolFunction


def chat(
    messages: list[ChatMessage], tools: list[ToolSchema] | None = None
) -> ChatCompletionMessage:
    """
    调用大模型对话
    messages: 消息列表，如 [{"role": "user", "content": "你好"}]
    tools:    可选，OpenAI function-calling 格式的工具定义列表
    返回:     assistant message 对象（含 content，可能含 tool_calls）
    """
    params = {
        "model": MODEL,
        "messages": messages,
        # reasoning.effort="none" 关闭思考模式；num_ctx=8192 设置 8k 上下文
        "extra_body": {"reasoning": {"effort": "none"}, "options": {"num_ctx": 8192}},
    }
    if tools:
        params["tools"] = tools
    # 不做异常处理：仅当模型回复与工具调用都为空（解析失败）时重试，直到成功
    while True:
        msg = client.chat.completions.create(**params).choices[0].message
        if msg.content or msg.tool_calls:
            return msg
        # print("[llms] 模型输出解析失败：无文本回复且无有效工具调用，自动重试...")


if __name__ == "__main__":
    from tools import TOOLS  # 工具 schema 统一在 tools.py 维护，此处不自定义

    msg = chat(
        [
            {"role": "system", "content": "你是一个助手，请用中文回答问题。"},
            {"role": "user", "content": "北京天气是什么？"},
        ],
        tools=TOOLS,
    )
    print(msg)  # 有工具调用时这里就能看到 name='get_weather'
