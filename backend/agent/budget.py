"""Keep the per-request context window distinct from cumulative provider billing."""

from .compaction import Context, size, tool_digest
from .prompt import SUMMARY_PROMPT

MAX_OUTPUT = 4096
MIN_OUTPUT = 512
FRAMING = 256
MAX_PLAN_READS = 3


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
    emit(
        "usage",
        f"{count} tokens" if count else "服务未报告用量",
        usage=usage,
        total_tokens=task["tokens"],
    )
    if task["tokens"] > limit:
        raise ValueError(f"任务累计用量 {task['tokens']:,} tokens，超出预算 {limit:,}，已停止执行。")
    if not count:
        raise ValueError("模型服务未返回 Token 用量，无法执行预算控制")


def fits_repair(context, tools, remaining, window):
    # Do not discard a tested worktree because another repair cannot afford its prompt.
    minimum = size(context.messages("", [])) + size(tools) + 256
    return minimum <= min(window, remaining - FRAMING - MIN_OUTPUT)


def request_payload(
    context, turns, tools, remaining, *, analysis, window, emit, planning=False, repeated=False
):
    # Serialized bytes are a conservative proxy. Only provider usage is billed.
    hard = min(window, remaining - FRAMING - MIN_OUTPUT)
    tool_cost = size(tools)
    minimum = size(context.messages("", []))
    final = False
    if analysis:
        prompt = min(window, size(context.messages("".join(context.sections), turns)))
        reserve = 2 * (prompt + MAX_OUTPUT + FRAMING) + tool_cost + 6000
        final = len(turns) >= 2 or minimum + tool_cost > hard or remaining < reserve
    if final:
        emit("step", "停止查找文件，汇总已有证据")
        observations = [item["content"] for turn in turns for item in turn if item["role"] == "tool"]
        evidence = ["\n补充读取记录：\n" + "\n".join(observations)] if observations else []
        context = Context(SUMMARY_PROMPT, context.request, evidence + context.sections)
        turns = []
        minimum = size(context.messages("", []))
        tool_cost = 0
    elif planning and (
        repeated
        or len(turns) >= MAX_PLAN_READS
        or minimum + tool_cost + 256 > hard
        or remaining < 2 * (MAX_OUTPUT + FRAMING) + minimum + tool_cost
    ):
        # Finish with evidence, without offering another read or exposing write tools.
        final = True
        emit("step", "结束只读调研，整理实施方案")
        context = Context(
            context.system + "根据现有证据直接给出方案，明确待核实的细节，不再调用工具。",
            context.request,
            tool_digest(turns, observation_bytes=3200) + context.sections,
        )
        turns = []
        minimum = size(context.messages("", []))
        tool_cost = 0
    required = minimum + tool_cost + (256 if turns else 0)
    if required > window:
        raise ValueError(
            f"单次上下文窗口为 {window:,} 字节，无法容纳完整请求、方案和工具定义，请调整 LITE_CONTEXT_BYTES。"
        )
    if required > hard:
        raise ValueError(f"本任务剩余 {remaining:,} tokens，预算不足以继续。可带着当前需求新建任务。")

    # As the task budget shrinks, prefer leaving enough for subsequent reasoning and verification.
    target = min(hard, max(6000, remaining // 3, minimum + tool_cost + 2048))
    messages = context.fit(turns, target - tool_cost, emit=emit)
    output = min(MAX_OUTPUT, remaining - FRAMING - tool_cost - size(messages))
    if output < MIN_OUTPUT:
        raise ValueError("剩余 Token 预算不足以生成回答，请新建任务")
    payload = {"messages": messages, "max_tokens": output}
    if not final:
        payload["tools"] = tools
    return payload
