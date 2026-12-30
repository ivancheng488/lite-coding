"""Separate pinned instructions from replaceable repository and conversation evidence."""

import json
import re

from .compaction import DEFAULT_CONTEXT_BYTES, Context, excerpt
from .overview import clip, overview
from .prompt import system_prompt


def history_digest(history, request, plan):
    """Rebuild from task events so follow-ups work after a restart, without hidden model state."""
    lines = []
    seen = {request, plan, ""}
    labels = {"user": "需求", "answer": "答复", "plan": "先前方案", "finding": "审查"}
    skip_chat = False
    for event in reversed(history):
        kind = event["kind"]
        if event.get("conversation"):
            skip_chat = True
        if skip_chat:
            if kind == "user":
                skip_chat = False
            continue
        text = event["text"]
        if kind == "test":
            text = "验证 " + event.get("status", "") + " " + excerpt(text, 480)
        elif kind in labels:
            if text in seen or (
                kind == "user"
                and (text.startswith("批准方案 V") or request.startswith(text + "\n补充要求"))
            ):
                continue
            seen.add(text)
            text = labels[kind] + " " + excerpt(text, 960)
        else:
            continue
        lines.append(text)
    if not lines:
        return ""
    return "\n历史摘要（仅供参考）\n" + "\n".join(reversed(lines))


def diff_sections(diff, window):
    if not diff:
        return []
    # Keep paths from the middle of long patches discoverable after excerpting.
    if len(diff.encode()) <= window // 3:
        return ["\n当前差异（节选）\n" + diff]
    headers = re.findall(r"^diff --git .+$", diff, re.MULTILINE)
    parts = []
    if headers:
        parts.append(f"\n变更清单（共 {len(headers)} 项）\n" + "\n".join(headers))
    parts.append("\n当前差异（节选）\n" + excerpt(diff, window))
    return parts


def initial_context(task, files, action, history, diff, emit, window=DEFAULT_CONTEXT_BYTES):
    writable = action == "approve"
    request = "当前请求\n" + task["request"]
    plan = task["plan"] if writable or action == "revise" else ""
    if plan:
        request += ("\n批准的方案\n" if writable else "\n待修订方案\n") + plan
    sections = diff_sections(diff, window)
    if task["intent"] != "review":
        sections.append(excerpt(history_digest(history, task["request"], plan), window))
    if task["intent"] == "analysis":
        emit("step", "在本地整理目录、依赖和源码声明")
        sections.append("\n" + overview(files))
    else:
        sections.append("\n文件列表（前 100 项）\n" + "\n".join(sorted(files)[:100]))
    return Context(system_prompt(task["intent"], writable), request, sections)


class AnalysisEvidence:
    """Deduplicate reads across rounds, but reset the byte allowance each round."""

    def __init__(self):
        self.seen = set()

    def begin_round(self):
        self.remaining = 5400

    def read(self, handler, name, args, label, emit):
        signature = (name, json.dumps(args, sort_keys=True))
        if signature in self.seen:
            return "重复查询，请参考之前的结果。"
        if self.remaining <= 0:
            return "本轮读取已达到上限。"
        value = handler(**args)
        excerpt = clip(value, min(3200, self.remaining))
        self.remaining -= len(excerpt.encode())
        self.seen.add(signature)
        emit("tool", label)
        return label + "\n" + excerpt + ("\n[节选]" if excerpt != value else "")
