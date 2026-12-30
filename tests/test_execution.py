import json

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.main import create_app
from backend.store import Store


def call(name, **args):
    return {
        "tool_calls": [
            {"id": "op", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
        ]
    }


def read(line=1):
    return call("read", path="app.py", line=line)


def edit(n):
    return call("edit", path="app.py", before=f"value = {n}", after=f"value = {n + 1}")


@pytest.fixture
def execution(tmp_path, monkeypatch):
    monkeypatch.setenv("LITE_MODEL", "test-coder")
    monkeypatch.setenv("LITE_BASE_URL", "http://localhost:1234/v1")
    replies = [{"content": "逐步修改 app.py"}]
    sent = []

    def respond(req):
        payload = json.loads(req.content)
        sent.append(payload)
        message = replies.pop(0)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": message.pop("_finish", "stop"),
                        "message": {"role": "assistant", **message},
                    }
                ],
                "usage": {"total_tokens": 100},
            },
        )

    transport = httpx.MockTransport(respond)
    with TestClient(create_app(tmp_path, transport=transport)) as client:
        repo = client.post(
            "/api/repos",
            json={
                "name": "demo",
                "files": {"app.py": "value = 0\n" + "\n".join(f"# line {n}" for n in range(2, 61))},
            },
        ).json()["id"]
        key = client.post(
            "/api/tasks",
            json={
                "text": "修改变量",
                "engine": "model",
                "intent": "code",
                "repo": repo,
            },
        ).json()["id"]
        path = "/api/tasks/" + key
        assert finish(client, path)["status"] == "waiting"
        yield client, path, replies, sent, transport


def finish(client, path):
    assert "event: end" in client.get(path + "/events").text
    return client.get(path).json()


def execute(client, path, action="approve", version=1):
    client.post(path, json={"action": action, "version": version}).raise_for_status()
    return finish(client, path)


def names(request):
    return {t["function"]["name"] for t in request["tools"]}


def test_repeat_hint_preserves_all_tools_and_resets_after_edit(execution):
    client, path, replies, sent, _ = execution
    replies.extend([read(), read(), edit(0), read(), {"content": "完成"}])
    result = execute(client, path)
    assert names(sent[1]) == names(sent[3]) == names(sent[4])
    assert "均已出现" in sent[3]["messages"][0]["content"]
    assert "均已出现" not in sent[4]["messages"][0]["content"]
    assert sum(e["kind"] == "tool" and e["text"].startswith("read") for e in result["events"]) == 3
    assert "value = 1" in sent[-1]["messages"][-1]["content"]
    assert "+value = 1" in result["diff"]


def test_read_only_stall_pauses_and_can_retry_without_a_new_plan(execution):
    client, path, replies, sent, _ = execution
    replies.extend([read() for _ in range(12)])
    result = execute(client, path)
    assert result["status"] == "paused" and result["can_resume"] and not result["diff"]
    assert len(sent) == 5 and names(sent[-1]) == names(sent[1])
    replies[:] = [edit(0), {"content": "完成"}]
    result = execute(client, path, "resume")
    assert "+value = 1" in result["diff"] and result["version"] == 1
    assert "上次执行重复读取" in sent[-2]["messages"][1]["content"]
    assert "value = 0" in sent[-2]["messages"][1]["content"]
    assert "上次执行重复读取" not in sent[-1]["messages"][1]["content"]
    assert not result["can_resume"]


def test_productive_approval_has_no_fixed_round_limit(execution):
    client, path, replies, sent, _ = execution
    replies.extend([edit(i) for i in range(36)] + [{"content": "完成"}])
    result = execute(client, path)
    assert result["status"] == "unverified" and "+value = 36" in result["diff"]
    assert len(sent) == 38


def test_pause_preserves_changes_and_restarts_from_checkpoint(execution, tmp_path):
    client, path, replies, sent, transport = execution
    replies.extend([edit(0), edit(1), read(), read(), read(), read()])
    paused = execute(client, path)
    assert paused["status"] == "paused" and "+value = 2" in paused["diff"]
    assert paused["can_resume"] and paused["version"] == 1
    with TestClient(create_app(tmp_path, transport=transport)) as reopened:
        assert reopened.post(path, json={"action": "resume", "version": 2}).status_code == 409
        replies.extend([edit(2), {"content": "完成"}])
        result = execute(reopened, path, "resume")
        assert "逐步修改 app.py" in str(sent[-2]) and "+value = 2" in str(sent[-2])
        assert "value = 2\n# line 2" in sent[-2]["messages"][1]["content"]
        assert result["status"] == "unverified" and "+value = 3" in result["diff"]
        assert result["revision"] != paused["revision"] and result["tokens"] == 900
        assert reopened.post(path, json={"action": "resume", "version": 1}).status_code == 409


def test_legacy_failed_v2_retries_only_the_approved_version(execution, tmp_path):
    client, path, replies, sent, _ = execution
    store = Store(tmp_path)
    task = store.get(path.split("/")[-1])
    task.update(version=2, status="failed", plan="第二版，修改变量")
    store.save(task)
    store.event(task, "plan", task["plan"], version=2)
    store.event(task, "user", "批准方案 V2")
    store.event(task, "error", "超过 12 轮工具调用，已停止")
    assert client.get(path).json()["can_resume"]
    assert client.post(path, json={"action": "resume", "version": 1}).status_code == 409
    replies.extend([edit(0), {"content": "完成"}])
    result = execute(client, path, "resume", 2)
    assert result["status"] == "unverified" and "第二版" in str(sent[-2])
    assert result["version"] == 2 and "+value = 1" in result["diff"]


def test_resume_can_verify_existing_edits_without_another_write(execution):
    client, path, replies, _, _ = execution
    replies.extend([edit(0), read(), read(), read(), read()])
    result = execute(client, path)
    assert result["status"] == "paused"
    replies.append({"content": "已完成修改"})
    verified = execute(client, path, "resume")
    assert verified["status"] == "unverified" and verified["revision"] == result["revision"]
    assert any(e["kind"] == "test" for e in verified["events"])


def test_stalled_approval_does_not_enable_hidden_tools(execution):
    client, path, replies, sent, _ = execution
    replies.extend([read(), read(), call("shell", command="unapproved")])
    result = execute(client, path)
    assert "shell" not in names(sent[-1])
    assert result["status"] == "failed" and not result["can_resume"]
    assert "越权" in result["events"][-1]["text"] and not result["diff"]
    assert client.post(path, json={"action": "resume", "version": 1}).status_code == 409


def test_many_distinct_read_ranges_are_progress_even_without_writes(execution):
    client, path, replies, sent, _ = execution
    replies.extend(
        [call("read", path="app.py", line=i, limit=1) for i in range(1, 21)]
        + [edit(0), {"content": "完成"}]
    )
    result = execute(client, path)
    assert result["status"] == "unverified" and "+value = 1" in result["diff"]
    assert all("read" in names(req) for req in sent[1:])
    assert all("均已出现" not in str(req) for req in sent[1:])


def test_read_cursor_has_no_gap_after_character_or_line_cutoff():
    from backend.tools.filesystem import read as read_file

    files = {"file": "a" * 3100 + "\n" + "b" * 3100 + "\nend"}
    first = read_file(files, "file", 1)
    assert "line=2" in first and first.startswith("a" * 3100) and "end" not in first
    more = read_file(files, "file", 2, limit=1)
    assert more.startswith("b" * 3100) and "line=3" in more
    assert read_file(files, "file", 3) == "end"
    with pytest.raises(ValueError):
        read_file(files, "file", 4)


def test_same_arguments_with_changed_content_reset_duplicate_streak():
    from backend.agent.loop import Progress

    progress = Progress()
    calls = read()["tool_calls"]
    for text, expected in [("a", 0), ("a", 1), ("b", 0)]:
        progress.observe(calls, [{"content": text}])
        assert progress.duplicates == expected


def batch_calls(*messages):
    calls = [message["tool_calls"][0] for message in messages]
    return {"tool_calls": [dict(item, id=f"op-{idx}") for idx, item in enumerate(calls)]}


def test_overlapping_ranges_and_changing_search_terms_do_not_hide_a_stall(execution):
    client, path, replies, sent, _ = execution
    replies.extend(
        [batch_calls(read(i), call("search", text=f"missing-{i}"), read(1)) for i in range(1, 13)]
    )
    result = execute(client, path)
    assert result["status"] == "paused" and result["can_resume"]
    assert len(sent) <= 6 and not result["diff"]
    assert any("重复" in event["text"] for event in result["events"] if event["kind"] == "step")


def test_oversized_batch_does_not_discard_an_edit_or_run_part_of_the_batch(execution):
    client, path, replies, sent, _ = execution
    replies.extend(
        [edit(0), batch_calls(edit(1), *[read(i) for i in range(1, 13)]), {"content": "完成"}]
    )
    result = execute(client, path)
    assert result["status"] == "unverified" and "+value = 1" in result["diff"]
    assert "+value = 2" not in result["diff"]
    results = [m for m in sent[-1]["messages"] if m["role"] == "tool"][-13:]
    assert len(results) == 13 and all("未执行" in m["content"] for m in results)


def test_previous_oversized_v2_retry_is_recoverable(execution, tmp_path):
    client, path, _, _, _ = execution
    store = Store(tmp_path)
    task = store.get(path.split("/")[-1])
    task.update(version=2, status="failed", plan="新版方案")
    store.save(task)
    store.event(task, "plan", task["plan"], version=2)
    store.event(task, "user", "批准方案 V2")
    store.event(task, "error", "超过 12 轮工具调用，已停止")
    store.event(task, "user", "继续执行方案 V2")
    store.event(task, "error", "单轮工具调用次数超限")
    assert client.get(path).json()["can_resume"]
    store.event(task, "user", "另一个需求")
    store.event(task, "error", "单轮工具调用次数超限")
    assert not client.get(path).json()["can_resume"]


def test_active_execution_converges_after_overlapping_reads(execution):
    client, path, replies, sent, _ = execution
    replies.extend([read(), read(2), edit(0), {"content": "已修改"}])
    result = execute(client, path)
    assert result["status"] == "unverified" and "+value = 1" in result["diff"]
    assert "重复" in sent[3]["messages"][0]["content"]
    assert any(e["kind"] == "usage" and "elapsed_ms" in e for e in result["events"])


def test_read_large_limit_returns_valid_page():
    from backend.tools.filesystem import read as read_file

    files = {"file": "\n".join(str(i) for i in range(1, 121))}
    page = read_file(files, "file", 1, limit=300)
    assert page.splitlines()[:100] == [str(i) for i in range(1, 101)]
    assert "line=101" in page


def test_stall_survives_a_single_new_query_and_search_matches_read(execution):
    client, path, replies, sent, _ = execution
    replies.extend(
        [
            read(),
            call("search", text="value ="),
            call("list_files", prefix="", offset=0),
            read(12),
            read(3),
        ]
    )
    result = execute(client, path)
    assert result["status"] == "paused" and len(sent) == 6
    assert all("elapsed_ms" in e for e in result["events"] if e["kind"] == "tool")


def test_only_reuse_successful_reads_from_same_approval():
    from backend.agent.context import resume_source

    approval = {"kind": "user", "text": "批准方案 V2"}
    resume = {"kind": "user", "text": "继续执行方案 V2"}
    read_event = {"kind": "tool", "text": "read src/a b.py · 第 2 行起"}
    failed = {"kind": "tool", "text": "read other · 第 1 行起 · 失败"}
    history = [approval, read_event, read_event, failed, failed, failed, resume]
    files = {"src/a b.py": "first\ncurrent", "other": "wrong"}
    source = resume_source(history, files, 2)
    assert "current" in source and "first" not in source and "wrong" not in source
    assert not resume_source(history, files, 1)
    assert not resume_source(history, {}, 2)
    assert not resume_source([{"kind": "user", "text": "新需求"}, *history[1:]], files, 2)


def test_approval_does_not_pause_when_new_lines_are_a_minority(execution):
    client, path, replies, sent, _ = execution
    replies.extend([call("read", path="app.py", line=1, limit=k) for k in (40, 42, 44, 46)])
    replies.extend([edit(0), {"content": "已修改"}])
    result = execute(client, path)
    assert result["status"] == "unverified" and "+value = 1" in result["diff"]
    assert "# line 46" in sent[-2]["messages"][-1]["content"]


def test_full_history_still_stops_real_loop(execution):
    client, path, replies, sent, _ = execution
    first = call("read", path="app.py", line=1, limit=30)
    second = call("read", path="app.py", line=31, limit=30)
    replies.extend([first, second] * 12)
    result = execute(client, path)
    assert result["status"] == "paused" and result["can_resume"]
    assert len(sent) == 6
    assert all(e["kind"] != "compact" for e in result["events"])
    assert "# line 16" in sent[-1]["messages"][3]["content"]
    assert sent[-1]["messages"][3]["content"] == sent[-1]["messages"][7]["content"]


def test_incomplete_tool_batch_never_runs_and_prior_work_survives(execution):
    client, path, replies, sent, _ = execution
    replies.extend([edit(0), dict(edit(1), _finish="length"), dict(edit(1), _finish="length")])
    result = execute(client, path)
    assert result["status"] == "paused" and result["can_resume"]
    assert "+value = 1" in result["diff"] and "+value = 2" not in result["diff"]
    assert result["tokens"] == 400 and len(sent) == 4
    assert all(set(req) <= {"model", "messages", "tools"} for req in sent)
    assert sum(e["kind"] == "tool" for e in result["events"]) == 1
