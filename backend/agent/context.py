"""Separate pinned instructions from replaceable repository and conversation evidence."""

import json
from collections import Counter
from dataclasses import dataclass

from ..tools.filesystem import read
from .overview import clip, overview
from .payload import has_tool_markup
from .prompt import system_prompt


@dataclass
class Context:
    system: str
    request: str
    sections: list


def history_text(history, request, plan):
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
        if kind in ("answer", "plan") and has_tool_markup(text):
            continue
        if kind == "test":
            text = "验证 " + event.get("status", "") + " " + text
        elif kind in labels:
            if text in seen or (
                kind == "user"
                and (text.startswith("批准方案 V") or request.startswith(text + "\n补充要求"))
            ):
                continue
            seen.add(text)
            text = labels[kind] + " " + text
        else:
            continue
        lines.append(text)
    if not lines:
        return ""
    return "\n历史记录（仅供参考）\n" + "\n".join(reversed(lines))


def resume_source(history, files, version):
    """Recover one hot range for the first request only, using the current checkout."""
    resume = f"继续执行方案 V{version}"
    events = iter(reversed(history))
    current = next((e for e in events if e["kind"] == "user"), None)
    if not current or current["text"] != resume:
        return ""
    ranges = Counter()
    for event in events:
        if event["kind"] in ("user", "plan"):
            if event["kind"] != "user" or event["text"] not in (resume, f"批准方案 V{version}"):
                return ""
            break
        if event["kind"] != "tool":
            continue
        if "read_path" in event:
            ranges[event["read_path"], event["read_line"]] += 1
        elif event["text"].startswith("read ") and event["text"].endswith(" 行起"):
            # Older versions persisted only the display label of a successful read.
            path, _, line = event["text"][5:-3].rpartition(" · 第 ")
            if line.isdecimal() and len(line) <= 12:
                ranges[path, int(line)] += 1
    else:
        return ""
    for (path, line), hits in ranges.most_common():
        if hits < 2:
            break
        if path not in files:
            continue
        try:
            source = read(files, path, line)
        except (ValueError, KeyError, OSError):
            continue
        return f"\n上次执行重复读取 {path} 第 {line} 行起共 {hits} 次。以下为当前工作区源码，按需补查缺失范围。\n{source}\n"
    return ""


def initial_context(task, files, action, history, diff, emit):
    writable = action == "approve"
    request = "当前请求\n" + task["request"]
    plan = task["plan"] if writable or action == "revise" else ""
    if plan:
        request += ("\n批准的方案\n" if writable else "\n待修订方案\n") + plan
    sections = ["\n当前差异\n" + diff] if diff else []
    if task["intent"] != "review":
        sections.append(history_text(history, task["request"], plan))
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
        return excerpt + ("\n[节选]" if excerpt != value else "")
