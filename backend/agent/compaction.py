"""Build a bounded, protocol-valid view of a conversation without extra model calls."""

import json
from dataclasses import dataclass

from .overview import clip

DEFAULT_CONTEXT_BYTES = 24000
OMITTED = "\n[…节选…]\n"


def size(value):
    """Bytes in the compact, UTF-8 JSON wire representation, including escaping."""
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())


def text_size(text):
    return size(text) - 2  # surrounding quotes


def excerpt(text, space):
    """Preserve both the location and the final diagnostic, including for escaped data."""
    if space <= 0:
        return ""
    if text_size(text) <= space:
        return text
    room = space - text_size(OMITTED)
    if room < 16:
        return ""
    raw = text.encode()
    while room > 0:
        head = room // 2
        result = (
            raw[:head].decode(errors="ignore") + OMITTED + raw[-(room - head) :].decode(errors="ignore")
        )
        cost = text_size(result)
        if cost <= space:
            return result
        room = min(room - 1, room * space // cost)
    return ""


def pack(parts, space):
    """Share bytes between sections, redistributing the unused share of short sections."""
    parts = [p for p in parts if p]
    if not parts or space <= 0:
        return ""
    remaining = space
    selected = [""] * len(parts)
    for rank, idx in enumerate(sorted(range(len(parts)), key=lambda i: len(parts[i]))):
        share = remaining // (len(parts) - rank)
        selected[idx] = excerpt(parts[idx], share)
        remaining -= text_size(selected[idx])
    return "".join(selected)


def tool_digest(turns, *, observation_bytes=320):
    """Retain outcomes and evidence, never old reasoning or full write arguments."""
    changes, observations = {}, {}
    latest_test = ""
    for turn in turns:
        calls = turn[0].get("tool_calls") or []
        if not calls:
            # A model answer followed by the verifier's correction request.
            latest_test = "最近验证反馈 " + excerpt(turn[-1]["content"], 1600)
            continue
        for call, result in zip(calls, turn[1:]):
            fn = call["function"]
            name = fn["name"]
            args = json.loads(fn["arguments"])
            target = args.get("path", args.get("text", args.get("prefix", args.get("command", ""))))
            label = name + " " + clip(str(target), 240)
            if "line" in args or "offset" in args:
                label += " @" + str(args.get("line", args.get("offset")))[:20]
            text = result["content"]
            if name in ("create", "edit", "report_finding") and not text.startswith("工具错误"):
                changes[label] = label + " · " + excerpt(text, 120)
                if name in ("create", "edit"):
                    # A read/search from before an edit may describe a superseded file.
                    observations.clear()
            elif name in ("run_tests", "run_command"):
                latest_test = label + " · " + excerpt(text, 1200)
            elif text.startswith("工具错误"):
                changes[label + " feedback"] = label + " · " + excerpt(text, 360)
            else:
                observations.pop(label, None)
                observations[label] = label + " · " + excerpt(text, observation_bytes)
    parts = ["\n历史测试记录（可能已过时）\n" + latest_test] if latest_test else []
    if changes:
        parts.append("\n历史操作与验证（以当前工作区为准）\n" + "\n".join(changes.values()))
    if observations:
        parts.append("\n早期查询节选（可重新读取）\n" + "\n".join(reversed(list(observations.values()))))
    return parts


def turn_size(turn):
    return sum(size(message) + 1 for message in turn)


def shrink_turn(turn, space):
    """Keep all call IDs, arguments and provider fields together, or fold the entire turn."""
    if not turn[0].get("tool_calls"):
        return None
    shell = [turn[0], *[dict(item, content="") for item in turn[1:]]]
    room = space - turn_size(shell)
    if room < 96 * (len(turn) - 1):
        return None
    order = sorted(range(1, len(turn)), key=lambda i: len(turn[i]["content"]))
    for rank, index in enumerate(order):
        share = room // (len(order) - rank)
        value = excerpt(turn[index]["content"], share)
        shell[index]["content"] = value
        room -= text_size(value)
    return shell


@dataclass
class Context:
    system: str
    request: str
    sections: list

    def messages(self, sections, turns):
        return [
            {"role": "system", "content": self.system},
            {"role": "user", "content": self.request + sections},
            *(message for turn in turns for message in turn),
        ]

    def fit(self, turns, available, *, emit):
        """Only complete assistant/tool exchanges can cross the compaction boundary."""
        before = self.messages("".join(self.sections), turns)
        original = size(before)
        if original <= available:
            return before
        room = available - size(self.messages("", []))
        if room < 0 or (turns and room < 256):
            raise ValueError(
                "上下文或剩余 Token 预算不足，无法完整保留当前请求和方案，请缩短需求或方案。"
            )

        recent = []
        # Leave space for the diff, previous decisions and older tool evidence.
        recent_room = room * 2 // 3
        for turn in reversed(turns):
            cost = turn_size(turn)
            if cost <= recent_room:
                recent.append(turn)
                recent_room -= cost
                room -= cost
            else:
                if not recent:
                    shorter = shrink_turn(turn, recent_room)
                    if shorter:
                        recent.append(shorter)
                        room -= turn_size(shorter)
                break
        folded = len(turns) - len(recent)
        sections = tool_digest(turns[:folded]) + self.sections
        compact = self.messages(pack(sections, room), reversed(recent))
        after = size(compact)
        detail = f" · 汇总 {folded} 轮" if folded else ""
        if after > available:
            raise ValueError("压缩后仍超出上下文窗口，已停止请求")
        emit(
            "compact",
            f"压缩上下文 · {original:,} → {after:,} 字节{detail}",
            before_bytes=original,
            after_bytes=after,
            folded_turns=folded,
        )
        return compact
