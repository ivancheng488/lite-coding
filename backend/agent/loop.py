"""Run one bounded model conversation on a private workspace snapshot."""

import asyncio
import inspect
import json

from ..models.base import ChatModel
from ..tools.registry import ToolRegistry
from .budget import fits_repair, record_usage, remaining_tokens, request_payload
from .checks import Checks
from .compaction import DEFAULT_CONTEXT_BYTES, OMITTED
from .context import AnalysisEvidence, initial_context

MAX_ROUNDS = 12
MAX_CALLS_PER_ROUND = 12


async def generate(
    task,
    files,
    action,
    history,
    base,
    *,
    model: ChatModel,
    limit,
    emit,
    diff="",
    window=DEFAULT_CONTEXT_BYTES,
):
    analysis = task["intent"] == "analysis"
    planning = action != "approve" and task["intent"] in ("code", "plan")
    queries = set()
    repeated = False
    evidence = AnalysisEvidence() if analysis else None
    checks = Checks(files, emit) if action == "approve" else None
    turns = []
    context = await asyncio.to_thread(initial_context, task, files, action, history, diff, emit, window)
    tools = ToolRegistry(
        files, base, emit, intent=task["intent"], approved=action == "approve", checks=checks
    )

    for step in range(MAX_ROUNDS):
        remaining = remaining_tokens(task, limit)
        emit("step", f"请求 {model.name} · 第 {step + 1} 轮")
        payload = request_payload(
            context,
            turns,
            tools.schemas,
            remaining,
            analysis=analysis,
            window=window,
            emit=emit,
            planning=planning,
            repeated=repeated,
        )

        reply = await model.complete(**payload)
        record_usage(task, reply.usage, limit, emit)
        if reply.truncated:
            raise ValueError("模型输出被截断，请缩小任务范围")
        calls = reply.message.get("tool_calls") or []
        if not calls:
            if not reply.message.get("content"):
                raise ValueError("模型未返回内容")
            if checks and files.version:
                can_retry = step + 1 < MAX_ROUNDS and fits_repair(
                    context, tools.schemas, limit - task["tokens"], window
                )
                feedback = await checks.feedback(task, can_retry=can_retry)
                if feedback:
                    turns.append([reply.message, {"role": "user", "content": feedback}])
                    continue
            return reply.message["content"]
        if "tools" not in payload:
            raise ValueError("模型没有按要求输出总结，已停止工具调用")
        if len(calls) > MAX_CALLS_PER_ROUND:
            raise ValueError("单轮工具调用次数超限")

        if planning:
            # Skip a redundant batch as a whole so no orphaned tool call enters the next request.
            batch = {
                (
                    c["function"]["name"],
                    json.dumps(json.loads(c["function"]["arguments"]), sort_keys=True),
                )
                for c in calls
            }
            if batch <= queries:
                repeated = True
                continue
            queries.update(batch)

        results = [result async for result in run_tools(calls, tools, evidence, emit)]
        turns.append([reply.message, *results])
    raise ValueError(f"超过 {MAX_ROUNDS} 轮工具调用，已停止")


async def run_tools(calls, tools, evidence, emit):
    if evidence is not None:
        evidence.begin_round()
    for call in calls:
        name = call["function"]["name"]
        # An unauthorized tool ends the run. Ordinary argument errors can be corrected.
        handler = tools.resolve(name)
        args = json.loads(call["function"]["arguments"])
        label = name + " " + str(args.get("path", args.get("prefix", "")))[:240]
        try:
            if evidence is not None:
                result = await asyncio.to_thread(evidence.read, handler, name, args, label, emit)
            else:
                if inspect.iscoroutinefunction(handler):
                    result = await handler(**args)
                elif name == "search":
                    result = await asyncio.to_thread(handler, **args)
                else:
                    result = handler(**args)
                if name != "report_finding":
                    emit("tool", label)
        except (KeyError, ValueError, TypeError) as exc:
            result = "工具错误：" + str(exc)
            emit("tool", label + " · 失败")
        if len(result) > 6000:
            result = result[:4000] + OMITTED + result[-(2000 - len(OMITTED)) :]
        yield {"role": "tool", "tool_call_id": call["id"], "content": result}
