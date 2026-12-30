"""Drive the model until it finishes, fails, is cancelled, or stops making progress."""

import asyncio
import inspect
import json
from collections import deque
from dataclasses import replace
from itertools import count
from time import perf_counter

from ..models.base import ChatModel
from ..tools.registry import ToolRegistry
from .checks import Checks
from .context import AnalysisEvidence, initial_context, resume_source
from .payload import (
    DUPLICATE_BATCHES,
    checked_completion,
    has_tool_markup,
    request_payload,
)

OMITTED = "\n[…节选…]\n"
MAX_CALLS_PER_ROUND = 12


class ExecutionPaused(Exception):
    """Stop at a safe boundary where an approved worktree can be checkpointed."""


def observations(call, result):
    """Count source lines once even when cursors, range sizes or queries change."""
    content = result["content"]
    if not content or content.startswith(
        ("工具错误：", "重复查询，请参考之前的结果。", "本轮读取已达到上限。")
    ):
        return
    fn = call["function"]
    name = fn["name"]
    if name == "read":
        args = json.loads(fn["arguments"])
        rows = content.split("\n")
        if rows[-1].startswith(("[已读第 ", "[第 ")) and "line=" in rows[-1]:
            rows.pop()
        for line, row in enumerate(rows, args["line"]):
            if row.strip():
                yield hash((args["path"], line, row[:300]))
                if len(row) > 300:
                    yield hash((args["path"], line, row))
    elif name == "search":
        for match in content.splitlines():
            parts = match.split(":", 2)
            if len(parts) == 3 and parts[1].isdecimal():
                yield hash((parts[0], int(parts[1]), parts[2].removeprefix(" ")))
    elif name == "report_finding":
        yield hash((name, json.dumps(json.loads(fn["arguments"]), sort_keys=True)))
    elif name == "list_files":
        for path in content.splitlines():
            yield hash((name, path))
    else:
        yield hash((name, content))


class Progress:
    """Tolerate a reread, but catch repeated overlap interspersed with new queries."""

    def __init__(self):
        self.recent = deque(maxlen=64)
        self.stalls = deque(maxlen=DUPLICATE_BATCHES + 1)
        self.duplicates = 0

    def observe(self, calls, results, *, exact=False):
        batch = {item for call, result in zip(calls, results) for item in observations(call, result)}
        new = batch.difference(*self.recent)
        stalled = not new if exact else not batch or len(new) * 4 < len(batch)
        self.recent.append(batch)
        self.stalls.append(stalled)
        self.duplicates = sum(self.stalls) if stalled else 0


async def generate(
    task,
    files,
    action,
    history,
    base,
    *,
    model: ChatModel,
    emit,
    diff="",
):
    analysis = task["intent"] == "analysis"
    planning = action != "approve" and task["intent"] in ("code", "plan")
    progress = Progress()
    plan_queries = set()
    evidence = AnalysisEvidence() if analysis else None
    checks = Checks(files, emit) if action == "approve" else None
    turns = []
    context = await asyncio.to_thread(initial_context, task, files, action, history, diff, emit)
    first_context = context
    if checks:
        source = await asyncio.to_thread(resume_source, history, files, task.get("version"))
        if source:
            first_context = replace(context, sections=[source, *context.sections])
            emit("step", "已从当前工作区载入上次反复查看的代码片段")
    tools = ToolRegistry(
        files, base, emit, intent=task["intent"], approved=action == "approve", checks=checks
    )

    for step in count(1):
        # A turn ends at the tool-result boundary. A new result is progress even
        # when no file changed, e.g. reading another range of a large module.
        if checks and progress.duplicates >= DUPLICATE_BATCHES:
            raise ExecutionPaused(
                f"最近 {len(progress.stalls)} 轮中有 {DUPLICATE_BATCHES} 轮未获得新信息，已暂停以避免重复调用。"
            )
        emit("step", f"请求 {model.name} · 第 {step} 轮")
        payload = request_payload(
            first_context if step == 1 else context,
            turns,
            tools.schemas,
            emit=emit,
            planning=planning,
            repeated=progress.duplicates,
        )

        reply = await checked_completion(model, task, emit, **payload)
        if reply.truncated:
            reason = "重试后模型输出仍不完整，未执行本轮工具调用。"
            if checks:
                raise ExecutionPaused(reason)
            text = reply.message.get("content")
            if (
                not reply.message.get("tool_calls")
                and isinstance(text, str)
                and text.strip()
                and not has_tool_markup(text)
            ):
                reason += "\n\n以下为未完成的回复：\n\n" + text
            raise ValueError(reason)
        calls = reply.message.get("tool_calls") or []
        if not calls:
            if not isinstance(reply.message.get("content"), str) or not reply.message["content"].strip():
                raise ValueError("模型未返回内容")
            if checks and (files.version or task.get("partial_version") == task.get("version", 0)):
                feedback = await checks.feedback(task)
                if feedback:
                    turns.append([reply.message, {"role": "user", "content": feedback}])
                    progress = Progress()
                    continue
            return reply.message["content"]
        if "tools" not in payload:
            raise ValueError("模型没有按要求输出总结，已停止工具调用")

        if planning:
            batch = {
                (fn["name"], json.dumps(json.loads(fn["arguments"]), sort_keys=True))
                for fn in (call["function"] for call in calls)
            }
            if batch <= plan_queries:
                progress.duplicates = 1
                continue
            plan_queries.update(batch)

        version = files.version if checks else None
        results = [result async for result in run_tools(calls, tools, evidence, emit)]
        turns.append([reply.message, *results])
        if planning:
            continue
        if checks and files.version != version:
            progress = Progress()
        else:
            progress.observe(calls, results, exact=checks is not None or analysis)
            if progress.duplicates == 1:
                emit("step", "工具结果重复，提示模型检查已有证据和缺失信息")


async def run_tools(calls, tools, evidence, emit):
    if len(calls) > MAX_CALLS_PER_ROUND:
        # Reject the entire batch before any side effects and keep all tool IDs paired.
        for call in calls:
            tools.resolve(call["function"]["name"])
        reason = f"本批 {len(calls)} 个调用全部未执行，请拆成每批最多 {MAX_CALLS_PER_ROUND} 个调用。"
        emit("step", reason)
        for call in calls:
            yield {"role": "tool", "tool_call_id": call["id"], "content": "工具错误：" + reason}
        return
    if evidence is not None:
        evidence.begin_round()
    for call in calls:
        name = call["function"]["name"]
        # An unauthorized tool ends the run. Ordinary argument errors can be corrected.
        handler = tools.resolve(name)
        args = json.loads(call["function"]["arguments"])
        label = name + " " + str(args.get("path", args.get("prefix", "")))[:240]
        if name == "read" and "line" in args:
            label += f" · 第 {str(args['line'])[:12]} 行起"
        started = perf_counter()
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
                    location = (
                        {"read_path": args["path"], "read_line": args["line"]} if name == "read" else {}
                    )
                    emit("tool", label, elapsed_ms=round((perf_counter() - started) * 1000), **location)
        except (KeyError, ValueError, TypeError) as exc:
            result = "工具错误：" + str(exc)
            emit("tool", label + " · 失败", elapsed_ms=round((perf_counter() - started) * 1000))
        if len(result) > 6000:
            result = result[:4000] + OMITTED + result[-(2000 - len(OMITTED)) :]
        yield {"role": "tool", "tool_call_id": call["id"], "content": result}
