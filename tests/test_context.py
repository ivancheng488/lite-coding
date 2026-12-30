import asyncio
import copy
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.agent.context import Context, initial_context
from backend.agent.loop import generate
from backend.agent.payload import request_payload
from backend.main import create_app
from backend.models.base import Reply


def ignore(*args, **kwargs):
    pass


def batch(idx, results, reasoning="", name="read", path="src/a.py"):
    calls = []
    replies = []
    for n, result in enumerate(results):
        key = f"{idx}-{n}"
        args = json.dumps({"path": path, "line": n * 100 + 1})
        calls.append({"type": "function", "id": key, "function": {"name": name, "arguments": args}})
        replies.append({"role": "tool", "tool_call_id": key, "content": result})
    return [{"role": "assistant", "tool_calls": calls, "reasoning_content": reasoning}, *replies]


def assert_pairs(messages):
    pending = []
    for msg in messages:
        if msg["role"] == "tool":
            assert pending.pop(0) == msg["tool_call_id"]
        else:
            assert not pending
            pending = [call["id"] for call in msg.get("tool_calls", [])]
    assert not pending


@pytest.mark.parametrize("mode", ["approve", "qa", "analysis", "plan"])
def test_full_transcript_over_128k_preserves_all_results_and_provider_fields(mode):
    source = "中文" * 800 + "MIDDLE" + "x" * 900
    turns = [batch(i, [source, source], "provider-field") for i in range(16)]
    turns.append(
        [{"role": "assistant", "content": "验证"}, {"role": "user", "content": "failure feedback"}]
    )
    saved = copy.deepcopy(turns)
    ctx = Context("system", "approved plan" * 1000, ["patch" * 10000])
    payload = request_payload(ctx, turns, [], planning=mode == "plan", emit=ignore)
    messages = payload["messages"]
    assert_pairs(messages)
    assert messages[1]["content"] == ctx.request + "".join(ctx.sections)
    assert messages[2:] == [message for turn in saved for message in turn]
    assert ("tools" in payload) == (mode in ("approve", "qa", "analysis"))
    assert turns == saved


def test_long_followup_keeps_goal_recent_decisions_and_review_isolation():
    history = [{"kind": "user", "text": "FIRST goal"}]
    history.extend({"kind": "answer", "text": str(i) + "x" * 1500} for i in range(25))
    history.extend([{"kind": "answer", "text": "LAST decision"}, {"kind": "user", "text": "continue"}])
    task = {"intent": "qa", "request": "continue"}
    context = initial_context(task, {}, "follow", history, "", ignore)
    text = context.request + "".join(context.sections)
    assert "x" * 1500 in text
    assert "FIRST goal" in text and "LAST decision" in text and text.count("continue") == 1
    task["intent"] = "review"
    review = initial_context(task, {}, "follow", history, "", ignore)
    assert "FIRST goal" not in str(review) and "LAST decision" not in str(review)


@pytest.mark.parametrize("usage", [{}, None, {"total_tokens": None}, {"prompt_tokens": "unknown"}])
def test_unreported_usage_does_not_block_answers(usage):
    class Model:
        name = "stub"

        async def complete(self, **kwargs):
            return Reply({"content": "done"}, usage)

    task = {"intent": "qa", "request": "hello", "tokens": 100000}
    events = []
    result = asyncio.run(
        generate(
            task,
            {},
            "start",
            [],
            {},
            model=Model(),
            emit=lambda kind, text, **kw: events.append((kind, text)),
        )
    )
    assert result == "done" and task["tokens"] == 100000
    assert ("usage", "服务未报告用量") in events


def test_long_agent_run_keeps_history_and_counts_only_provider_usage():
    calls = []
    events = []

    class Model:
        name = "long"

        async def complete(self, *, messages, tools):
            idx = len(calls)
            assert_pairs(messages)
            assert len(messages) == 2 + 2 * idx
            calls.append(messages)
            msg = (
                batch(idx, [""], "thought" * 24, path=f"src/{idx}.py")[0]
                if idx < 9
                else {"role": "assistant", "content": "done"}
            )
            return Reply(msg, {"total_tokens": 1000})

    task = {"intent": "qa", "request": "查看实现", "tokens": 0}
    files = {f"src/{idx}.py": "abcd" * 1400 for idx in range(9)}
    answer = asyncio.run(
        generate(
            task,
            files,
            "start",
            [],
            files.copy(),
            model=Model(),
            emit=lambda kind, text, **kw: events.append((kind, kw)),
        )
    )
    assert answer == "done" and len(calls) == 10 and task["tokens"] == 10000
    assert all(kind != "compact" for kind, _ in events)
    assert calls[-1][3]["content"] == files["src/0.py"]
    assert sum(kind == "usage" for kind, _ in events) == 10


def test_legacy_window_does_not_compact_or_persist_tool_bodies(tmp_path, monkeypatch):
    monkeypatch.setenv("LITE_BASE_URL", "http://localhost:1234/v1")
    monkeypatch.setenv("LITE_MODEL", "stub")
    monkeypatch.setenv("LITE_CONTEXT_BYTES", "4200")
    sent = []

    def respond(req):
        payload = json.loads(req.content)
        sent.append(payload)
        msg = batch(0, [""])[0] if len(sent) == 1 else {"role": "assistant", "content": "done"}
        return httpx.Response(200, json={"choices": [{"message": msg}], "usage": {"total_tokens": 300}})

    with TestClient(create_app(tmp_path, transport=httpx.MockTransport(respond))) as client:
        repo = client.post(
            "/api/repos", json={"name": "abc", "files": {"src/a.py": "SENSITIVE" * 800}}
        ).json()["id"]
        key = client.post(
            "/api/tasks", json={"repo": repo, "engine": "model", "intent": "qa", "text": "explain"}
        ).json()["id"]
        path = "/api/tasks/" + key
        assert "compact" not in client.get(path + "/events").text
        result = client.get(path).json()
    assert len(sent) == 2 and result["tokens"] == 600 and result["status"] == "done"
    assert sent[1]["messages"][-1]["content"].startswith("SENSITIVE" * 600)
    with TestClient(create_app(tmp_path)) as client:
        events = client.get(path).json()["events"]
        assert not any(e["kind"] == "compact" for e in events)
        assert "SENSITIVE" not in str(events)


def test_long_patch_and_plan_are_sent_intact():
    patch = "diff --git a/a b/a" + "中" * 60000 + "end"
    task = {"intent": "code", "request": "修复", "plan": "approved" * 6000}
    ctx = initial_context(task, {}, "approve", [], patch, ignore)
    prompt = request_payload(ctx, [], [], emit=ignore)["messages"][1]["content"]
    assert patch in prompt and task["plan"] in prompt


@pytest.mark.parametrize("spent", [0, 58094, 60000, 1000000])
def test_planning_keeps_tools_and_output_capacity_regardless_of_usage(spent):
    class Model:
        name = "scripted"

        async def complete(self, *, messages, tools=None):
            assert tools
            assert "需要支持删除任务功能" in messages[1]["content"]
            return Reply({"content": "方案"}, {"total_tokens": 807})

    files = {f"backend/module_{n}.py": "" for n in range(49)}
    task = {"intent": "code", "request": "需要支持删除任务功能", "tokens": spent}
    assert asyncio.run(generate(task, files, "follow", [], files, model=Model(), emit=ignore)) == "方案"
    assert task["tokens"] == spent + 807
