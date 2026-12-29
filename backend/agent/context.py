"""Assemble conversation history and bound the size of tool observations."""

import json

from .overview import clip, overview
from .prompt import SUMMARY_PROMPT, system_prompt


def initial_messages(task, files, action, history, diff, emit):
    analysis = task["intent"] == "analysis"
    writable = action == "approve"
    system = system_prompt(task["intent"], writable)
    if analysis:
        emit("step", "在本地整理目录、依赖和源码声明")
        context = "当前请求\n" + task["request"] + "\n" + overview(files)
    else:
        context = "文件列表（前 100 项）\n" + "\n".join(sorted(files)[:100])[:4000]
    if diff:
        context += "\n当前差异（节选）\n" + diff[:6000]
    if task["intent"] != "review":
        context += (
            "\n历史摘要\n"
            + "\n".join(
                e["text"][:800] for e in history[:-1] if e["kind"] in ("answer", "user", "plan")
            )[-4000:]
        )
    if not analysis:
        context += "\n当前请求\n" + task["request"]
    if writable or action == "revise":
        context += ("\n批准的方案\n" if writable else "\n待修订方案\n") + task["plan"]
    return [{"role": "system", "content": system}, {"role": "user", "content": context}]


def summary_messages(messages, space):
    # Drop intermediate reasoning and tool metadata on the final, tool-free request.
    question = messages[1]["content"]
    observations = "\n".join(m["content"] for m in messages if m["role"] == "tool")
    context = clip(question, space)
    if observations:
        context += clip("\n补充读取记录：\n" + observations, space - len(context.encode()))
    return [{"role": "system", "content": SUMMARY_PROMPT}, {"role": "user", "content": context}]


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


def trim_history(messages):
    # Keep the newest observations verbatim and preserve tool call / response pairs.
    for item in messages[2:-8]:
        if item["role"] == "tool" and len(item["content"]) > 500:
            item["content"] = item["content"][:450] + "\n[已裁剪，可重新读取]"
