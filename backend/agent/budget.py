"""Reserve room for answers and account for actual, task-wide model usage."""

import json

from .context import summary_messages
from .prompt import SUMMARY_PROMPT

MAX_OUTPUT = 4096


def remaining_tokens(task, limit):
    remaining = limit - task["tokens"]
    if remaining <= 0:
        raise ValueError("任务已达到 Token 预算")
    return remaining


def record_usage(task, usage, limit, emit):
    count = usage.get("total_tokens") or (
        usage.get("prompt_tokens", 0) + usage.get("completion_tokens", 0)
    )
    task["tokens"] += count
    emit("usage", f"{count} tokens" if count else "服务未报告用量", usage=usage)
    if task["tokens"] > limit:
        raise ValueError(f"任务累计用量 {task['tokens']:,} tokens，超出预算 {limit:,}，已停止执行。")
    if not count:
        raise ValueError("模型服务未返回 Token 用量，无法执行预算控制")


def request_payload(messages, tools, step, remaining, *, analysis):
    if not analysis:
        return {"messages": messages, "tools": tools, "max_tokens": min(MAX_OUTPUT, remaining)}
    # Use byte lengths as conservative estimates, never as reported token usage.
    size = len(json.dumps(messages, ensure_ascii=False).encode()) + 256
    tool_size = len(json.dumps(tools, ensure_ascii=False).encode())
    if step < 2 and remaining >= 2 * (size + MAX_OUTPUT) + tool_size + 6000:
        return {"messages": messages, "tools": tools, "max_tokens": MAX_OUTPUT}
    available = remaining - len(SUMMARY_PROMPT.encode()) - 256
    if available < 512:
        raise ValueError("剩余 Token 预算不足以生成分析，请新建任务后重试")
    space = available - min(MAX_OUTPUT, available // 2)
    summary = summary_messages(messages, space)
    used = len(summary[1]["content"].encode())
    return {"messages": summary, "max_tokens": min(MAX_OUTPUT, available - used)}
