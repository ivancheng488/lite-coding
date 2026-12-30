import asyncio
import copy
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.agent.compaction import Context, excerpt, size, text_size
from backend.agent.context import initial_context
from backend.agent.loop import generate
from backend.agent.payload import MAX_OUTPUT, request_payload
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


def test_complete_recent_batch_and_pinned_plan_survive_folding():
    task = {
        "request": "修复中文输入，禁止修改配置",
        "plan": "只允许改 src/a.py\n保留现有 API",
        "intent": "code",
    }
    context = initial_context(task, {"src/a.py": ""}, "approve", [], "diff" * 5000, ignore)
    turns = [
        batch(0, ["ok"], "old-private-reasoning" * 500, "edit"),
        batch(1, ["a" * 3000]),
        batch(2, ["one", "two"], "recent"),
    ]
    original = copy.deepcopy(turns)
    events = []
    result = context.fit(turns, 3600, emit=lambda *a, **k: events.append(k))
    assert size(result) <= 3600
    assert result[-3:] == turns[-1]
    assert_pairs(result)
    assert turns == original
    assert task["request"] in result[1]["content"] and task["plan"] in result[1]["content"]
    assert "edit src/a.py" in result[1]["content"]
    assert "old-private-reasoning" not in str(result)
    assert events[0]["folded_turns"] == 2 and events[0]["after_bytes"] == size(result)


def test_huge_batch_reduces_outputs_or_folds_all_calls():
    context = Context("system", "question", ["\nindex"])
    turn = batch(0, ["one", "中文" * 5000 + "LAST", "tail"], "provider-required")
    result = context.fit([turn], 2600, emit=ignore)
    assert_pairs(result)
    assert result[2] == turn[0]
    assert result[3]["content"] == "one" and result[4]["content"].endswith("LAST")
    assert result[5]["content"] == "tail" and size(result) <= 2600
    turn[0]["reasoning_content"] = "hidden" * 3000
    small = context.fit([turn], 800, emit=ignore)
    assert len(small) == 2 and "read src/a.py" in small[1]["content"]
    assert "hidden" not in str(small) and size(small) <= 800


def test_repair_preserves_latest_failure_and_discards_stale_evidence():
    turns = [batch(0, ["STALE"]), batch(1, ["ok"], name="edit")]
    turns.extend(
        [
            batch(2, ["new evidence"]),
            batch(3, ["new evidence"]),
            [
                {"role": "assistant", "content": "ready", "reasoning_content": "internal" * 2000},
                {"role": "user", "content": "隔离测试失败\n" + "x" * 5000 + "AssertionError: 1 != 2"},
            ],
        ]
    )
    result = Context("system", "fix", ["\nindex" * 2000]).fit(turns, 2400, emit=ignore)
    compressed = result[1]["content"]
    assert "AssertionError: 1 != 2" in compressed and "隔离测试失败" in compressed
    assert "STALE" not in compressed and "internal" not in compressed
    assert compressed.count("new evidence") == 1 and "edit src/a.py" in compressed


def test_long_followup_keeps_goal_recent_decisions_and_review_isolation():
    history = [{"kind": "user", "text": "FIRST goal"}]
    history.extend({"kind": "answer", "text": str(i) + "x" * 1500} for i in range(25))
    history.extend([{"kind": "answer", "text": "LAST decision"}, {"kind": "user", "text": "continue"}])
    task = {"intent": "qa", "request": "continue"}
    context = initial_context(task, {}, "follow", history, "", ignore)
    text = context.fit([], 1800, emit=ignore)[1]["content"]
    assert "FIRST goal" in text and "LAST decision" in text and text.count("continue") == 1
    task["intent"] = "review"
    review = initial_context(task, {}, "follow", history, "", ignore)
    assert "FIRST goal" not in str(review) and "LAST decision" not in str(review)


def test_json_escaping_and_analysis_summary():
    data = '中文😀\t"\n\\\x00' * 200
    for space in (0, 15, 44, 100, 500):
        part = excerpt(data, space)
        assert text_size(part) <= space and "\ufffd" not in part
    context = Context("system", "请分析当前项目", ["\n" + data * 10])
    payload = request_payload(
        context,
        [batch(0, ["关键证据"]), batch(1, ["补充证据"])],
        [],
        analysis=True,
        window=4200,
        emit=ignore,
    )
    assert "tools" not in payload
    assert "关键证据" in payload["messages"][1]["content"]
    assert "请分析当前项目" in payload["messages"][1]["content"]
    assert size(payload["messages"]) <= 4200
    assert payload["max_tokens"] == MAX_OUTPUT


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


def test_long_agent_run_is_bounded_and_counts_only_provider_usage():
    calls = []
    events = []

    class Model:
        name = "long"

        async def complete(self, *, messages, tools, max_tokens):
            idx = len(calls)
            assert_pairs(messages)
            assert size(messages) + size(tools) <= 7000
            assert max_tokens == MAX_OUTPUT
            calls.append(messages)
            msg = (
                batch(idx, [""], "thought" * 24)[0]
                if idx < 9
                else {"role": "assistant", "content": "done"}
            )
            return Reply(msg, {"total_tokens": 1000})

    task = {"intent": "qa", "request": "查看实现", "tokens": 0}
    files = {"src/a.py": "abcd" * 1400}
    answer = asyncio.run(
        generate(
            task,
            files,
            "start",
            [],
            files.copy(),
            model=Model(),
            window=7000,
            emit=lambda kind, text, **kw: events.append((kind, kw)),
        )
    )
    assert answer == "done" and len(calls) == 10 and task["tokens"] == 10000
    assert any(kind == "compact" and item["folded_turns"] >= 5 for kind, item in events)
    assert sum(kind == "usage" for kind, _ in events) == 10


def test_configured_window_emits_persistent_metadata_without_raw_content(tmp_path, monkeypatch):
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
        assert "compact" in client.get(path + "/events").text
        result = client.get(path).json()
    assert len(sent) == 2 and result["tokens"] == 600 and result["status"] == "done"
    assert size(sent[1]["messages"]) + size(sent[1]["tools"]) <= 4200
    with TestClient(create_app(tmp_path)) as client:
        event = next(e for e in client.get(path).json()["events"] if e["kind"] == "compact")
        assert event["after_bytes"] < event["before_bytes"]
        assert "SENSITIVE" not in str(event)


def test_long_patch_keeps_middle_file_and_pinned_request():
    patch = "".join(
        f"diff --git a/{name} b/{name}\n+" + "x" * 5000 + "\n" for name in ("a.py", "middle.py", "z.py")
    )
    ctx = initial_context(
        {"intent": "review", "request": "检查新代码"}, {}, "start", [], patch, ignore, window=3000
    )
    messages = ctx.fit([], 1300, emit=ignore)
    assert "middle.py" in messages[1]["content"]
    assert "检查新代码" in messages[1]["content"]
    assert size(messages) <= 1300


def test_mandatory_plan_never_silently_truncated():
    task = {"intent": "code", "request": "保持兼容", "plan": "大段用户批准的方案" * 500}
    ctx = initial_context(task, {}, "approve", [], "", ignore)
    with pytest.raises(ValueError, match="完整请求"):
        request_payload(ctx, [], [], analysis=False, window=4000, emit=ignore)


@pytest.mark.parametrize("spent", [0, 58094, 60000, 1000000])
def test_planning_keeps_tools_and_output_capacity_regardless_of_usage(spent):
    class Model:
        name = "scripted"

        async def complete(self, *, messages, max_tokens, tools=None):
            assert tools
            assert "需要支持删除任务功能" in messages[1]["content"]
            assert max_tokens == MAX_OUTPUT
            return Reply({"content": "方案"}, {"total_tokens": 807})

    files = {f"backend/module_{n}.py": "" for n in range(49)}
    task = {"intent": "code", "request": "需要支持删除任务功能", "tokens": spent}
    assert asyncio.run(generate(task, files, "follow", [], files, model=Model(), emit=ignore)) == "方案"
    assert task["tokens"] == spent + 807
