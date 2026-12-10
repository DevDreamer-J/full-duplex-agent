"""agent 展示窗口：由 app.py 在新终端窗口中启动

从 stdin 逐行接收 JSON 文本块（一行一块，块内换行由 JSON 转义承载），
原样打印到本窗口。本窗口不做任何格式判断，格式化全部在 app.py 完成。
"""

import json
import sys

EXIT_MARK = "__EXIT__"  # 收到即结束，与 app.py 约定一致


def main() -> None:
    """读管道直到收到退出标记或管道关闭"""
    # 新控制台默认代码页可能不是 UTF-8，先固定输出编码避免 emoji/中文乱码
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print("===agent 展示窗口（本窗口只负责显示，输入请在原终端进行）===", flush=True)
    for raw in sys.stdin.buffer:
        try:
            block: object = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            continue  # 坏行直接跳过，不让展示进程崩掉
        if block == EXIT_MARK:
            break
        print(block, flush=True)


if __name__ == "__main__":
    main()
