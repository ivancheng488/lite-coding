"""Prepare a single model request and track reported usage for display."""

import re
from time import perf_counter

MAX_PLAN_READS = 3
DUPLICATE_BATCHES = 3


def record_usage(task, usage, emit, *, elapsed_ms):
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
        f"{count} tokens · 模型 {elapsed_ms / 1000:.1f} 秒" if count else "服务未报告用量",
        elapsed_ms=elapsed_ms,
        usage=usage,
        total_tokens=task["tokens"],
    )


# Match protocol tags, never interpret text as permission to execute a tool.
_TOOL_TAG = re.compile(
    r"<\s*/?\s*[|｜]+\s*DSML\s*[|｜]+\s*(?:(?:tool_)?calls?|invoke|parameter)\b", re.IGNORECASE
)


def has_tool_markup(content):
    return isinstance(content, str) and bool(_TOOL_TAG.search(content))


async def checked_completion(model, task, emit, **payload):
    """Retry malformed protocol output once with the original permissions and history."""
    for attempt in range(2):
        started = perf_counter()
        reply = await model.complete(**payload)
        record_usage(task, reply.usage, emit, elapsed_ms=round((perf_counter() - started) * 1000))
        if reply.truncated:
            if attempt:
                return reply
            emit("step", "本轮输出被截断，保留已有结果并重试一次")
            instruction = "上次输出不完整。请根据已有证据精简重写本轮回复，优先给出结论，避免重复查询。若需调用工具，请分小批提交完整参数。"
        elif has_tool_markup(reply.message.get("content")):
            if attempt:
                raise ValueError("模型连续将工具指令写入正文，未获得有效答复。请重试。")
            emit("step", "模型返回了无效的工具指令，正在重新请求")
            instruction = (
                "需要使用工具时只能通过结构化 tool_calls 调用已提供的工具。"
                if payload.get("tools")
                else "当前没有可用工具，请根据已有信息回答。"
            )
        else:
            return reply
        system, *history = payload["messages"]
        payload["messages"] = [
            dict(
                system, content=system["content"] + "\n" + instruction + "不要在正文输出工具调用标签。"
            ),
            *history,
        ]


def request_payload(context, turns, tools, *, emit, planning=False, repeated=0):
    system = context.system
    if planning and (repeated or len(turns) >= MAX_PLAN_READS):
        emit("step", "结束只读调研，整理实施方案")
        system += "根据现有证据直接给出方案，明确待核实的细节，不再调用工具。"
        tools = None
    elif repeated >= DUPLICATE_BATCHES:
        emit("step", "未获得新证据，按现有结果回答")
        system += "查询没有带来新证据。请根据现有结果直接回答并标明不确定之处。"
        tools = None
    elif repeated:
        system += "查询重复或没有有效结果，大部分内容均已出现。请利用已有证据，只补查必要的缺失行。"
        if any(tool["function"]["name"] == "edit" for tool in tools):
            system += "选定方案中一个可独立完成的步骤，依据充分就用 edit 或 create 实施。无法安全修改时请说明缺少什么，不要猜测或重复通读。"
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": context.request + "".join(context.sections)},
        *(message for turn in turns for message in turn),
    ]
    payload = {"messages": messages}
    if tools is not None:
        payload["tools"] = tools
    return payload
