"""agent 可用的简单工具，以及配套的模型侧注册表（schema 与本地函数一处维护）"""

from __future__ import annotations

import random
import time
from collections.abc import Callable
from datetime import datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # 仅用于类型标注，避免运行时与 llms 形成模块重复加载
    from llms import ToolSchema

SLEEP_TIME: int = 10


def get_weather(city: str) -> str:
    """
    查询城市天气（模拟数据）
    输入中国城市汉语名字，随机返回一种天气。
    """
    weathers = ["晴", "阴", "雨", "雪", "霾", "沙"]
    time.sleep(SLEEP_TIME)
    return f"{city}：{random.choice(weathers)}"


def get_current_time() -> str:
    """
    查询当前系统时间
    无输入，返回格式如：2000年02月01日13时01分01秒
    """
    time.sleep(SLEEP_TIME)
    return datetime.now().strftime("%Y年%m月%d日%H时%M分%S秒")


# 注册给模型的工具 schema（name 必须与 FUNC_MAP 的键一致）
TOOLS: list[ToolSchema] = [
    {
        "type": "function",
        "function": {
            "name": "get_weather",
            "description": "查询城市天气",
            "parameters": {
                "type": "object",
                "properties": {"city": {"type": "string"}},
                "required": ["city"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_current_time",
            "description": "查询当前系统时间",
            "parameters": {"type": "object", "properties": {}},
        },
    },
]

# 工具名 -> 本地函数（均接收关键字参数，返回结果文本）
FUNC_MAP: dict[str, Callable[..., str]] = {
    "get_weather": get_weather,
    "get_current_time": get_current_time,
}


if __name__ == "__main__":
    print(get_weather("北京"))
    print(get_current_time())
