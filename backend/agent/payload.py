"""Prepare a single model request and track reported usage for display."""

from .compaction import Context, size, tool_digest
from .prompt import SUMMARY_PROMPT

MAX_OUTPUT = 4096
MAX_PLAN_READS = 3


def record_usage(task, usage, emit):
    """Incomplete usage metadata must never interrupt a task."""
    if not isinstance(usage, dict):
        usage = {}

    def tokens(key):
        value = usage.get(key)
        return value if type(value) is int and value > 0 else 0

    count = tokens("total_tokens") or (tokens("prompt_tokens") + tokens("completion_tokens"))
    task["tokens"] += count
    emit(
        "usage",
        f"{count} tokens" if count else "服务未报告用量",
        usage=usage,
        total_tokens=task["tokens"],
    )


def fits_repair(context, tools, window):
    # Preserve tested changes if the next request cannot hold the verifier feedback.
    return size(context.messages("", [])) + size(tools) + 256 <= window


def request_payload(context, turns, tools, *, analysis, window, emit, planning=False, repeated=False):
    tool_cost = size(tools)
    minimum = size(context.messages("", []))
    if analysis and (len(turns) >= 2 or minimum + tool_cost + (256 if turns else 0) > window):
        emit("step", "停止查找文件，汇总已有证据")
        observations = [item["content"] for turn in turns for item in turn if item["role"] == "tool"]
        evidence = ["\n补充读取记录：\n" + "\n".join(observations)] if observations else []
        context = Context(SUMMARY_PROMPT, context.request, evidence + context.sections)
        turns, tools, tool_cost = [], None, 0
    elif planning and (repeated or len(turns) >= MAX_PLAN_READS or minimum + tool_cost + 256 > window):
        emit("step", "结束只读调研，整理实施方案")
        context = Context(
            context.system + "根据现有证据直接给出方案，明确待核实的细节，不再调用工具。",
            context.request,
            tool_digest(turns, observation_bytes=3200) + context.sections,
        )
        turns, tools, tool_cost = [], None, 0
    if size(context.messages("", [])) + tool_cost + (256 if turns else 0) > window:
        raise ValueError(
            f"单次上下文窗口为 {window:,} 字节，无法容纳完整请求、方案和工具定义，请调整 LITE_CONTEXT_BYTES。"
        )
    messages = context.fit(turns, window - tool_cost, emit=emit)
    payload = {"messages": messages, "max_tokens": MAX_OUTPUT}
    if tools is not None:
        payload["tools"] = tools
    return payload
