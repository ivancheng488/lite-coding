"""Run one bounded model conversation on a private workspace snapshot."""

import asyncio
import inspect
import json

from ..models.base import ChatModel
from ..tools.registry import ToolRegistry
from .budget import record_usage, remaining_tokens, request_payload
from .checks import Checks
from .context import AnalysisEvidence, initial_messages, trim_history

MAX_ROUNDS = 12
MAX_CALLS_PER_ROUND = 12


async def generate(task, files, action, history, base, *, model: ChatModel, limit, emit, diff=""):
    analysis = task["intent"] == "analysis"
    evidence = AnalysisEvidence() if analysis else None
    checks = Checks(files, emit) if action == "approve" else None
    messages = await asyncio.to_thread(initial_messages, task, files, action, history, diff, emit)
    tools = ToolRegistry(
        files, base, emit, intent=task["intent"], approved=action == "approve", checks=checks
    )

    for step in range(MAX_ROUNDS):
        remaining = remaining_tokens(task, limit)
        emit("step", f"请求 {model.name} · 第 {step + 1} 轮")
        payload = request_payload(messages, tools.schemas, step, remaining, analysis=analysis)
        if "tools" not in payload:
            emit("step", "停止查找文件，汇总已有证据")

        reply = await model.complete(**payload)
        record_usage(task, reply.usage, limit, emit)
        if reply.truncated:
            raise ValueError("模型输出被截断，请缩小任务范围")
        calls = reply.message.get("tool_calls") or []
        if not calls:
            if not reply.message.get("content"):
                raise ValueError("模型未返回内容")
            if checks and files.version:
                feedback = await checks.feedback(task)
                if feedback and step + 1 < MAX_ROUNDS and task["tokens"] < limit:
                    messages.extend([reply.message, {"role": "user", "content": feedback}])
                    continue
            return reply.message["content"]
        if "tools" not in payload:
            raise ValueError("模型没有按要求输出总结，已停止工具调用")
        if len(calls) > MAX_CALLS_PER_ROUND:
            raise ValueError("单轮工具调用次数超限")

        messages.append(reply.message)
        async for result in run_tools(calls, tools, evidence, emit):
            messages.append(result)
        if not analysis:
            trim_history(messages)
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
        yield {"role": "tool", "tool_call_id": call["id"], "content": result[:6000]}
