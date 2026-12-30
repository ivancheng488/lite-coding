import json

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.agent.intent import ROUTER
from backend.main import create_app


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path)) as session:
        yield session


SOURCE = {"app.py": "def normalize(text):\n    return text\n"}


def decision(intent, answer="", usage=10):
    message = {"role": "assistant", "content": json.dumps({"intent": intent, "answer": answer})}
    return httpx.Response(
        200, json={"choices": [{"message": message}], "usage": {"total_tokens": usage}}
    )


def start(client, text="修复首尾空格处理", *, repo=None, **extra):
    if repo is None:
        imported = client.post("/api/repos", json={"name": "parser", "files": SOURCE})
        assert imported.is_success, imported.text
        repo = imported.json()["id"]
    res = client.post("/api/tasks", json={"repo": repo, "text": text, **extra})
    assert res.status_code == 200, res.text
    return "/api/tasks/" + res.json()["id"]


def finish(client, path):
    stream = client.get(path + "/events")
    assert stream.headers["content-type"].startswith("text/event-stream")
    assert "event: end" in stream.text
    return client.get(path).json()


def test_new_workspace_starts_empty(client):
    state = client.get("/api/state").json()
    assert state["repos"] == [] and state["tasks"] == []
    assert client.post("/api/tasks", json={"repo": "", "text": "分析项目"}).status_code == 400


def test_legacy_builtin_is_hidden_without_affecting_imported_repositories(tmp_path):
    from backend.store import Store

    store = Store(tmp_path)
    store.add_repo("demo", "legacy", "main", SOURCE, "")
    store.add_repo("user-owned", "legacy", "main", SOURCE, "")
    for key in ("demo", "user-owned"):
        store.save({"id": key, "repo": key, "title": key, "updated": 0, "status": "done"})
    with TestClient(create_app(tmp_path)) as session:
        state = session.get("/api/state").json()
        assert [r["id"] for r in state["repos"]] == ["user-owned"]
        assert [t["id"] for t in state["tasks"]] == ["user-owned"]
        assert session.get("/api/tasks/user-owned").is_success
        assert session.get("/api/tasks/demo").status_code == 404
        assert session.post("/api/tasks", json={"repo": "demo", "text": "分析项目"}).status_code == 400
        assert store.query("SELECT count(*) FROM tasks")[0][0] == 2


@pytest.fixture
def coding_client(tmp_path, monkeypatch):
    monkeypatch.setenv("LITE_MODEL", "test-coder")
    monkeypatch.setenv("LITE_BASE_URL", "http://localhost:1234/v1")

    def respond(request):
        payload = json.loads(request.content)
        if payload["messages"][0]["content"] == ROUTER:
            assert set(payload) == {"model", "messages"}
            state = json.loads(payload["messages"][1]["content"])
            return decision(
                "review" if state.get("previous_intent") and not state["pending_plan"] else "code"
            )
        tools = {t["function"]["name"] for t in payload["tools"]}
        messages = payload["messages"]
        if messages[-1]["role"] == "tool":
            assert messages[-1]["content"] == "ok"
            message = {"content": "完成"}
        elif "edit" in tools:
            args = {"path": "app.py", "before": "return text", "after": "return text.strip()"}
            call = {"name": "edit", "arguments": json.dumps(args)}
            message = {"tool_calls": [{"id": "edit1", "type": "function", "function": call}]}
        elif "report_finding" in tools:
            assert "return text.strip()" in messages[-1]["content"]
            message = {"content": "已检查修改行"}
        else:
            assert "create" not in tools
            message = {"content": "调整 normalize 函数，" + messages[-1]["content"]}
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"role": "assistant", **message}}],
                "usage": {"prompt_tokens": 80, "completion_tokens": 10},
            },
        )

    with TestClient(create_app(tmp_path, transport=httpx.MockTransport(respond))) as session:
        yield session


def test_only_current_approved_plan_may_edit(coding_client):
    client = coding_client
    path = start(client, engine="model")
    first = finish(client, path)
    assert first["status"] == "waiting"
    assert first["diff"] == ""
    assert client.post(path, json={"text": "保留内部空格", "action": "revise", "version": 1}).is_success
    second = finish(client, path)
    assert second["version"] == 2 and "保留内部空格" in second["plan"]
    assert client.post(path, json={"action": "approve", "version": 1}).status_code == 409
    assert client.get(path).json()["diff"] == ""
    assert client.post(path, json={"action": "approve", "version": 2}).is_success
    result = finish(client, path)
    assert result["status"] == "unverified"
    assert "+    return text.strip()" in result["diff"]
    assert client.post(path, json={"action": "approve", "version": 2}).status_code == 409


def test_import_and_analyze_snapshot(client):
    for filename in ("../secret", ".git/hooks/post-checkout", ".env", "x/../y", "/tmp/b", "a\\b"):
        res = client.post("/api/repos", json={"name": "sample", "files": {filename: "abc"}})
        assert res.status_code == 400
    key = client.post("/api/repos", json={"name": "sample", "files": {"app.py": "print(123)"}}).json()[
        "id"
    ]
    path = start(client, "分析项目结构", repo=key, intent="analysis")
    result = finish(client, path)
    assert "app.py" in result["events"][-1]["text"]
    assert result["diff"] == ""
    assert result["status"] == "done"
    assert client.post(path, json={"action": "approve", "version": 0}).status_code == 409


def test_model_can_edit_after_approval_and_review_changes(coding_client):
    client = coding_client
    path = start(client, engine="model")
    assert finish(client, path)["status"] == "waiting"
    assert client.post(path, json={"action": "approve", "version": 1}).is_success
    data = finish(client, path)
    assert data["tokens"] == 280
    assert data["verification"] == "未运行" and data["status"] == "unverified"
    assert "+    return text.strip()" in data["diff"]
    assert client.post(path, json={"action": "follow", "version": 1, "text": "审查代码"}).is_success
    reviewed = finish(client, path)
    assert reviewed["diff"] == data["diff"]
    assert reviewed["events"][-1]["text"] == "已检查修改行"


def test_local_mode_does_not_edit_imported_files(client):
    result = finish(client, start(client, intent="code"))
    assert result["status"] == "failed"
    assert "模型" in result["events"][-1]["text"]
    assert not result["diff"]


def test_configuration_is_local_and_does_not_expose_key(client):
    config = {"model": "local-coder", "url": "http://localhost:1234/v1", "key": "test-only-secret"}
    assert (
        client.post("/api/model", json=config, headers={"Origin": "https://example.org"}).status_code
        == 403
    )
    assert client.post("/api/model", json=config).is_success
    state = client.get("/api/state")
    assert state.json()["model"] == "local-coder"
    assert config["key"] not in state.text


def test_export_is_applicable_by_git(coding_client, tmp_path):
    import subprocess

    client = coding_client
    for name, text in SOURCE.items():
        (tmp_path / name).write_text(text)
    path = start(client, engine="model")
    finish(client, path)
    client.post(path, json={"action": "approve", "version": 1})
    finish(client, path)
    patch = client.get(path + "/patch").content
    subprocess.run(["git", "apply", "--check", "-"], cwd=tmp_path, input=patch, check=True)


@pytest.mark.parametrize("failure", ["permission", "cancel"])
def test_failed_or_cancelled_runs_cannot_change_a_snapshot(tmp_path, monkeypatch, failure):
    import asyncio

    monkeypatch.setenv("LITE_MODEL", "test-coder")
    monkeypatch.setenv("LITE_BASE_URL", "http://localhost:1234/v1")

    async def respond(request):
        if failure == "cancel":
            await asyncio.sleep(3)
        msg = {
            "role": "assistant",
            "tool_calls": [
                {
                    "id": "1",
                    "type": "function",
                    "function": {
                        "name": "create",
                        "arguments": '{"path":"file.txt","content":"forbidden"}',
                    },
                }
            ],
        }
        return httpx.Response(
            200,
            json={
                "choices": [{"message": msg}],
                "usage": {"total_tokens": 25},
            },
        )

    with TestClient(create_app(tmp_path, transport=httpx.MockTransport(respond))) as session:
        path = start(session, "审查项目", engine="model", intent="review")
        if failure == "cancel":
            session.post(path, json={"action": "cancel", "version": 0})
        result = finish(session, path)
        assert not result["diff"]
        assert result["status"] == ("cancelled" if failure == "cancel" else "failed")
        expected = {"permission": "越权", "cancel": "取消"}
        assert expected[failure] in result["events"][-1]["text"]


def test_sync_requires_a_remote_source(client):
    data = finish(client, start(client, "同步仓库", intent="sync"))
    assert data["status"] == "failed" and "远程" in data["events"][-1]["text"]


def test_reviewer_must_cite_existing_lines(tmp_path, monkeypatch):
    monkeypatch.setenv("LITE_MODEL", "test-coder")
    monkeypatch.setenv("LITE_BASE_URL", "http://localhost:1234/v1")

    def finding(line):
        args = {
            "path": "app.py",
            "line": line,
            "severity": "medium",
            "title": "空格处理",
            "description": "未去掉首尾空格",
        }
        return {
            "id": str(line),
            "type": "function",
            "function": {"name": "report_finding", "arguments": json.dumps(args)},
        }

    messages = iter([{"tool_calls": [finding(900), finding(2)]}, {"content": "完成审查"}])

    def respond(request):
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"role": "assistant", **next(messages)}}],
                "usage": {"total_tokens": 100},
            },
        )

    with TestClient(create_app(tmp_path, transport=httpx.MockTransport(respond))) as session:
        result = finish(session, start(session, "审查代码", engine="model", intent="review"))
        assert result["status"] == "done"
        findings = [e["finding"] for e in result["events"] if e["kind"] == "finding"]
        assert [f["line"] for f in findings] == [2]


def test_a_model_summary_does_not_prove_a_change(tmp_path, monkeypatch):
    monkeypatch.setenv("LITE_MODEL", "test-coder")
    monkeypatch.setenv("LITE_BASE_URL", "http://localhost:1234/v1")

    def respond(request):
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"role": "assistant", "content": "已完成修改"}}],
                "usage": {"total_tokens": 10},
            },
        )

    with TestClient(create_app(tmp_path, transport=httpx.MockTransport(respond))) as session:
        path = start(session, engine="model", intent="code")
        finish(session, path)
        session.post(path, json={"action": "approve", "version": 1})
        result = finish(session, path)
        assert result["status"] == "failed"
        assert "没有产生" in result["events"][-1]["text"]


def test_deepseek_preset_verifies_saves_and_survives_restart(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in ("DEEPSEEK_API_KEY", "LITE_BASE_URL", "LITE_API_KEY", "LITE_MODEL"):
        monkeypatch.delenv(name, raising=False)
    test_key = "mock-deepseek-test"
    settings = {"url": "https://api.deepseek.com", "model": "deepseek-flash", "key": test_key}
    calls = []

    def respond(req):
        assert req.url.host == "api.deepseek.com"
        if req.headers["Authorization"] != "Bearer " + test_key:
            return httpx.Response(401)
        calls.append(req.url.path)
        if req.url.path == "/models":
            return httpx.Response(200, json={"data": [{"id": "deepseek-flash"}]})
        assert json.loads(req.content)["model"] == "deepseek-flash"
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "仓库分析完成"}}], "usage": {"total_tokens": 25}},
        )

    transport = httpx.MockTransport(respond)
    with TestClient(create_app(transport=transport)) as session:
        assert not session.get("/api/state").json()["model"]
        bad = session.post("/api/model", json={**settings, "key": "rejected"})
        assert bad.status_code == 400 and "rejected" not in bad.text
        assert not (tmp_path / ".env").exists()
        saved = session.post("/api/model", json=settings)
        assert saved.is_success and test_key not in saved.text
        assert (tmp_path / ".env").stat().st_mode & 0o077 == 0

    with TestClient(create_app(transport=transport)) as session:
        state = session.get("/api/state")
        assert state.json()["model"] == "deepseek-flash"
        assert test_key not in state.text
        result = finish(session, start(session, "分析结构", engine="model", intent="analysis"))
        assert result["status"] == "done" and test_key not in str(result)
        assert calls == ["/models", "/chat/completions"]


def test_analysis_summarizes_after_repeated_queries(tmp_path, monkeypatch):
    monkeypatch.setenv("LITE_BASE_URL", "http://localhost:1234/v1")
    monkeypatch.setenv("LITE_MODEL", "test-coder")
    # Per-call usage from the mini-swe-agent failure. A tool-hungry model will
    # keep reading whenever tools are offered, including after it has enough data.
    usage = iter([1526, 2511, 4296, 5706, 6108, 7167, 6516, 6894, 5455, 7201, 7714])
    prompts = []

    def respond(req):
        payload = json.loads(req.content)
        prompts.append(payload["messages"])
        message = {"role": "assistant", "content": "入口为 src/core.py 中的 Runner"}
        if payload.get("tools"):
            call = {"name": "read", "arguments": json.dumps({"path": "src/core.py", "line": 1})}
            message = {
                "role": "assistant",
                "tool_calls": [{"type": "function", "id": "read1", "function": call}],
            }
        return httpx.Response(
            200, json={"choices": [{"message": message}], "usage": {"total_tokens": next(usage)}}
        )

    files = {f"docs/page-{i}.md": "example" for i in range(120)}
    files.update(
        {
            "pyproject.toml": '[project]\ndependencies=["httpx"]',
            "src/core.py": "class Runner:\n    pass\n# unique-observation",
        }
    )
    with TestClient(create_app(tmp_path, transport=httpx.MockTransport(respond))) as session:
        repo = session.post("/api/repos", json={"name": "sample", "files": files}).json()["id"]
        path = start(
            session,
            "分析这个项目的目录结构、技术栈和核心模块",
            repo=repo,
            engine="model",
            intent="analysis",
        )
        data = finish(session, path)
        assert data["status"] == "done", data["events"][-1]["text"]
        assert "Runner" in data["events"][-1]["text"] and not data["diff"]
        assert data["tokens"] == sum([1526, 2511, 4296, 5706, 6108]) and len(prompts) == 5
        assert "src/core.py" in str(prompts[0]) and "httpx" in str(prompts[0])
        assert str(prompts[-1]).count("unique-observation") == 1


def test_analysis_and_followup_keep_tools_after_high_usage(tmp_path, monkeypatch):
    monkeypatch.setenv("LITE_BASE_URL", "http://localhost:1234/v1")
    monkeypatch.setenv("LITE_MODEL", "test-coder")
    # A stale setting in an existing installation must have no effect.
    monkeypatch.setenv("LITE_TOKEN_BUDGET", "1")
    sent = []

    def respond(req):
        if json.loads(req.content)["messages"][0]["content"] == ROUTER:
            return decision("analysis")
        sent.append(json.loads(req.content))
        used = 100000 if len(sent) == 1 else 4200
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "分析完成"}}], "usage": {"total_tokens": used}},
        )

    with TestClient(create_app(tmp_path, transport=httpx.MockTransport(respond))) as session:
        assert "budget" not in session.get("/api/state").json()
        path = start(session, "分析项目", engine="model", intent="analysis")
        assert finish(session, path)["status"] == "done"
        session.post(path, json={"action": "follow", "text": "分析核心模块", "version": 0})
        data = finish(session, path)
        assert data["status"] == "done" and data["tokens"] == 104210
        assert sent[-1]["tools"] == sent[0]["tools"]
        assert "分析核心模块" in sent[-1]["messages"][1]["content"]
        assert all(set(req) <= {"model", "messages", "tools"} for req in sent)


def test_missing_model_answer_still_counts_usage(tmp_path, monkeypatch):
    monkeypatch.setenv("LITE_MODEL", "test-coder")
    monkeypatch.setenv("LITE_BASE_URL", "http://localhost:1234/v1")

    def respond(request):
        return httpx.Response(200, json={"choices": [], "usage": {"total_tokens": 73}})

    with TestClient(create_app(tmp_path, transport=httpx.MockTransport(respond))) as session:
        result = finish(session, start(session, "解释 normalize 函数", engine="model", intent="qa"))
        assert result["status"] == "failed"
        assert result["tokens"] == 73
        assert result["events"][-1]["kind"] == "error"
        assert result["diff"] == ""


def test_reconnect_only_replays_events_after_cursor(client):
    path = start(client, "查看工作区", intent="inspect")
    events = finish(client, path)["events"]
    cursor = events[0]["id"]
    stream = client.get(path + "/events", params={"after": cursor})
    replayed = [json.loads(line[6:]) for line in stream.text.splitlines() if line.startswith("data: ")]
    assert replayed == [*events[1:], {}]
    assert stream.text.count("event: end") == 1
    assert client.get("/api/tasks/missing/events").status_code == 404


def test_import_many_small_files_and_reject_empty_snapshot(client):
    files = {f"src/file_{i}.py": "pass\n" for i in range(1501)}
    response = client.post("/api/repos", json={"name": "many-files", "files": files})
    assert response.is_success, response.text
    task = finish(client, start(client, "查看工作区", repo=response.json()["id"], intent="inspect"))
    assert "1501 个文本文件" in task["events"][-1]["text"]
    assert client.post("/api/repos", json={"name": "empty", "files": {}}).status_code == 400


@pytest.mark.parametrize("count, size", [(1501, 1), (1, 9_000_000), (36, 250_000)])
def test_clone_text_files(monkeypatch, count, size):
    from subprocess import CompletedProcess

    from backend.git_workspace import remote_entries

    sha = b"a" * 40
    names = [f"src/{i}.txt" for i in range(count)]
    length = str(size).encode()
    value = b"x" * size
    tree = b"".join(
        b"100644 blob " + sha + b" " + length + b"\t" + name.encode() + b"\0" for name in names
    )

    def git(cmd, **kwargs):
        if "cat-file" in cmd:
            assert set(kwargs["input"].splitlines()) == {sha}
            data = (sha + b" blob " + length + b"\n" + value + b"\n") * len(kwargs["input"].splitlines())
        else:
            assert "ls-tree" in cmd
            data = tree
        return CompletedProcess(cmd, 0, stdout=data)

    monkeypatch.setattr("backend.git_workspace.subprocess.run", git)
    assert list(remote_entries(".")) == [
        b"100644 " + sha + b"\t" + path.encode() + b"\0" for path in names
    ]


@pytest.mark.parametrize("count, size", [(1, 9_000_000), (36, 250_000)])
def test_large_text_import_preserves_contents(client, tmp_path, count, size):
    from backend.store import Store

    files = {f"file-{i}.txt": "a" * size for i in range(count)}
    response = client.post("/api/repos", json={"name": "large", "files": files})
    assert response.is_success, response.text
    assert Store(tmp_path).files(response.json()["id"]) == files


def edit_value(before, after):
    args = {"path": "module.py", "before": f"value = {before}", "after": f"value = {after}"}
    return {
        "tool_calls": [
            {
                "id": str(after),
                "type": "function",
                "function": {"name": "edit", "arguments": json.dumps(args)},
            }
        ]
    }


def run_repair(tmp_path, monkeypatch, messages, *, usage=10):
    monkeypatch.setenv("LITE_MODEL", "test-coder")
    monkeypatch.setenv("LITE_BASE_URL", "http://localhost:1234/v1")
    requests = []
    replies = iter([{"content": "修复变量值"}, *messages])

    def respond(request):
        payload = json.loads(request.content)
        requests.append(payload)
        assert ("run_command" in {t["function"]["name"] for t in payload["tools"]}) == (
            len(requests) > 1
        )
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"role": "assistant", **next(replies)}}],
                "usage": {"total_tokens": usage},
            },
        )

    with TestClient(create_app(tmp_path, transport=httpx.MockTransport(respond))) as session:
        files = {
            "module.py": "value = 0\n",
            "test_module.py": """import unittest, module
class Tests(unittest.TestCase):
    def test_value(self):
        self.assertEqual(module.value, 2)
""",
        }
        repo = session.post("/api/repos", json={"name": "repair", "files": files}).json()["id"]
        path = start(session, "修复变量值", repo=repo, engine="model", intent="code")
        assert finish(session, path)["status"] == "waiting"
        session.post(path, json={"action": "approve", "version": 1}).raise_for_status()
        result = finish(session, path)
    return result, requests


def test_repair_is_bounded_and_never_reports_failed_checks_as_done(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock

    verify = AsyncMock(return_value=("测试失败", "AssertionError"))
    monkeypatch.setattr("backend.agent.checks.verify", verify)
    messages = []
    for i in range(3):
        messages.extend([edit_value(i, i + 1), {"content": "请验证"}])
    data, requests = run_repair(tmp_path, monkeypatch, messages)
    assert data["status"] == "needs_fix" and data["verification"] == "测试失败"
    assert verify.await_count == 3 and len(requests) == 7
    assert "+value = 3" in data["diff"] and data["tokens"] == 70
    assert "AssertionError" in requests[3]["messages"][-1]["content"]


def test_unapproved_command_rolls_back_private_checkout(tmp_path, monkeypatch):
    invalid = {
        "tool_calls": [{"id": "2", "type": "function", "function": {"name": "shell", "arguments": "{}"}}]
    }
    result, _ = run_repair(tmp_path, monkeypatch, [edit_value(0, 1), invalid])
    assert result["status"] == "failed" and not result["diff"]
    assert not list((tmp_path / "workspaces").iterdir())


def test_docker_repair_and_cached_check(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock

    runner = AsyncMock(side_effect=[("测试失败", "AssertionError"), ("测试通过", "OK")])
    monkeypatch.setattr("backend.verify.shutil.which", lambda name: "/bin/docker")
    monkeypatch.setattr("backend.verify.execute", runner)
    run = {
        "tool_calls": [
            {"id": "test", "type": "function", "function": {"name": "run_tests", "arguments": "{}"}}
        ]
    }
    result, requests = run_repair(
        tmp_path,
        monkeypatch,
        [edit_value(0, 1), {"content": "初次修改"}, edit_value(1, 2), run, {"content": "已修复"}],
    )
    tests = [e for e in result["events"] if e["kind"] == "test"]
    assert [e["status"] for e in tests] == ["测试失败", "测试通过"], tests
    assert "AssertionError" in requests[3]["messages"][-1]["content"]
    assert "测试通过" in requests[-1]["messages"][-1]["content"]
    assert result["status"] == "done" and "+value = 2" in result["diff"]
    assert result["tokens"] == 60
    assert runner.await_count == 2


@pytest.mark.parametrize("reason", ["cancel", "provider_error"])
def test_interrupted_second_approval_preserves_checkpoint(tmp_path, monkeypatch, reason):
    import asyncio
    import threading

    monkeypatch.setenv("LITE_MODEL", "test-coder")
    monkeypatch.setenv("LITE_BASE_URL", "http://localhost:1234/v1")
    after_edit = threading.Event()
    replies = iter(
        [
            {"content": "方案"},
            edit_value(0, 1),
            {"content": "已编辑"},
            {"content": "方案二"},
            edit_value(1, 2),
            None,
        ]
    )

    async def respond(request):
        if json.loads(request.content)["messages"][0]["content"] == ROUTER:
            return decision("code")
        msg = next(replies)
        tokens = 10
        if msg is None:
            after_edit.set()
            if reason == "cancel":
                await asyncio.sleep(15)
            return httpx.Response(500)
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"role": "assistant", **msg}}],
                "usage": {"total_tokens": tokens},
            },
        )

    with TestClient(create_app(tmp_path, transport=httpx.MockTransport(respond))) as session:
        repo = session.post(
            "/api/repos", json={"name": "app", "files": {"module.py": "value = 0\n"}}
        ).json()["id"]
        path = start(session, "修改变量", repo=repo, engine="model", intent="code")
        finish(session, path)
        session.post(path, json={"action": "approve", "version": 1}).raise_for_status()
        first = finish(session, path)
        assert "+value = 1" in first["diff"]
        session.post(
            path, json={"action": "follow", "version": 1, "text": "修改为 2"}
        ).raise_for_status()
        assert finish(session, path)["status"] == "waiting"
        session.post(path, json={"action": "approve", "version": 2}).raise_for_status()
        assert after_edit.wait(6)
        if reason == "cancel":
            session.post(path, json={"action": "cancel", "version": 2}).raise_for_status()
        last = finish(session, path)
        assert last["status"] == ("cancelled" if reason == "cancel" else "failed")
        assert last["diff"] == first["diff"] and last["revision"] == first["revision"]
        assert last["verification"] == first["verification"]
    assert [p.name for p in (tmp_path / "workspaces").iterdir()] == [first["workspace"]]


def test_repair_continues_and_publishes_changes_after_high_usage(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock

    verify = AsyncMock(side_effect=[("测试失败", "AssertionError"), ("测试通过", "ok")])
    monkeypatch.setattr("backend.agent.checks.verify", verify)
    data, requests = run_repair(
        tmp_path,
        monkeypatch,
        [edit_value(0, 1), {"content": "完成一次修改"}, edit_value(1, 2), {"content": "修复完成"}],
        usage=35000,
    )
    assert len(requests) == 5 and data["tokens"] == 175000
    assert verify.await_count == 2 and "AssertionError" in requests[3]["messages"][-1]["content"]
    assert data["status"] == "done" and "+value = 2" in data["diff"]


def test_identity_then_feature_request_reaches_approval_and_edit(tmp_path, monkeypatch):
    monkeypatch.setenv("LITE_MODEL", "test-coder")
    monkeypatch.setenv("LITE_BASE_URL", "http://localhost:1234/v1")
    prompts = []

    def respond(request):
        body = json.loads(request.content)
        if body["messages"][0]["content"] == ROUTER:
            assert "tools" not in body
            state = json.loads(body["messages"][1]["content"])
            if "previous_intent" not in state:
                return decision("chat", "我是 Lite Coding")
            return decision("code")
        prompts.append(body)
        tools = {tool["function"]["name"] for tool in body.get("tools", [])}
        if "edit" in tools and body["messages"][-1]["role"] == "tool":
            message = {"content": "已修改"}
        elif tools:
            name = "edit" if "edit" in tools else "read"
            args = {"path": "app.py"}
            if name == "edit":
                args.update(before="return text", after="return text.strip()")
            else:
                args.update(line=1)
            fn = {"name": name, "arguments": json.dumps(args)}
            message = {"tool_calls": [{"id": str(len(prompts)), "type": "function", "function": fn}]}
        else:
            message = {"content": "根据 app.py 制定方案"}
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"role": "assistant", **message}}],
                "usage": {"total_tokens": 1800},
            },
        )

    with TestClient(create_app(tmp_path, transport=httpx.MockTransport(respond))) as client:
        path = start(client, "你是谁", engine="model")
        intro = finish(client, path)
        assert intro["status"] == "done" and intro["tokens"] == 10 and not prompts
        assert "Lite Coding" in intro["events"][-1]["text"]
        client.post(
            path, json={"action": "follow", "text": "需要支持删除任务功能", "version": 0}
        ).raise_for_status()
        plan = finish(client, path)
        assert plan["status"] == "waiting" and not plan["diff"]
        assert len(prompts) <= 4 and "tools" not in prompts[-1]
        assert "需要支持删除任务功能" in str(prompts[-1]) and "def normalize" in str(prompts[-1])
        assert sum(e["kind"] == "tool" for e in plan["events"]) == 1
        client.post(path, json={"action": "approve", "version": 1}).raise_for_status()
        result = finish(client, path)
        assert "+    return text.strip()" in result["diff"]
        assert result["tokens"] == 20 + len(prompts) * 1800


DSML = '\n<｜｜DSML｜｜ calls>\n<｜｜DSML｜｜ invoke name="read">\n</｜｜DSML｜｜ invoke>\n</｜｜DSML｜｜ calls>'


@pytest.mark.parametrize("recover", [True, False])
def test_analysis_retries_protocol_text_without_executing_it(tmp_path, monkeypatch, recover):
    monkeypatch.setenv("LITE_BASE_URL", "http://localhost:1234/v1")
    monkeypatch.setenv("LITE_MODEL", "deepseek-flash")
    requests = []

    def respond(req):
        payload = json.loads(req.content)
        requests.append(payload)
        n = len(requests)
        if n in (1, 2, 4) and (n != 4 or recover):
            fn = {"name": "read", "arguments": json.dumps({"path": f"src/{n}.py", "line": 1})}
            msg = {"tool_calls": [{"id": str(n), "function": fn, "type": "function"}]}
        elif n == 3:
            msg = {"content": DSML}
        elif not recover:
            msg = {"content": "正在查看文件 <||DSML||tool_calls>"}
        else:
            msg = {"content": "后端由入口和任务调度模块组成。"}
        return httpx.Response(
            200,
            json={"choices": [{"message": {"role": "assistant", **msg}}], "usage": {"total_tokens": 10}},
        )

    with TestClient(create_app(tmp_path, transport=httpx.MockTransport(respond))) as client:
        files = {f"src/{i}.py": f"value = {i}" for i in (1, 2, 4)}
        repo = client.post("/api/repos", json={"name": "analysis", "files": files}).json()["id"]
        result = finish(
            client, start(client, "介绍项目后端实现", repo=repo, engine="model", intent="analysis")
        )
    assert len(requests) == (5 if recover else 4)
    assert all(
        {t["function"]["name"] for t in req["tools"]} == {"read", "search", "list_files"}
        for req in requests
    )
    assert not any("DSML" in str(req) for req in requests) and "DSML" not in str(result["events"])
    assert result["tokens"] == len(requests) * 10
    assert sum(e["kind"] == "tool" for e in result["events"]) == (3 if recover else 2)
    assert result["status"] == ("done" if recover else "failed")
    assert result["events"][-1]["kind"] == ("answer" if recover else "error")
    assert any(e["kind"] == "answer" for e in result["events"]) == recover


def test_old_protocol_answer_is_displayed_as_failure_without_rewriting_history(tmp_path, client):
    from backend.store import Store

    path = start(client, "介绍项目后端实现", intent="inspect")
    task = finish(client, path)
    store = Store(tmp_path)
    store.event(task, "answer", DSML)
    detail = client.get(path).json()
    assert detail["status"] == "failed" and detail["events"][-1]["kind"] == "error"
    assert "DSML" not in client.get(path + "/events").text
    assert client.get("/api/state").json()["tasks"][0]["status"] == "failed"
    assert (
        json.loads(
            store.query("SELECT data FROM events WHERE task=? ORDER BY id DESC LIMIT 1", task["id"])[0][
                0
            ]
        )["text"]
        == DSML
    )
    store.event(task, "answer", "已正常回答")
    assert client.get(path).json()["status"] == "done"


@pytest.mark.parametrize("again", [False, True])
def test_deepseek_length_retry_keeps_history_and_counts_usage(tmp_path, monkeypatch, again):
    monkeypatch.setenv("LITE_BASE_URL", "https://api.deepseek.com")
    monkeypatch.setenv("LITE_MODEL", "deepseek-flash")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "mock")
    sent = []

    def respond(req):
        body = json.loads(req.content)
        sent.append(body)
        n = len(sent)
        if n == 1:
            msg = {
                "tool_calls": [
                    {
                        "id": "one",
                        "type": "function",
                        "function": {
                            "name": "read",
                            "arguments": json.dumps({"path": "app.py", "line": 1}),
                        },
                    }
                ]
            }
            reason = "tool_calls"
        elif n == 2 or again:
            msg = {"content": "未完成的长文本"}
            reason = "length"
        else:
            msg = {"content": "分析完成"}
            reason = "stop"
        return httpx.Response(
            200,
            json={
                "choices": [{"finish_reason": reason, "message": {"role": "assistant", **msg}}],
                "usage": {"total_tokens": n * 100},
            },
        )

    with TestClient(create_app(tmp_path, transport=httpx.MockTransport(respond))) as client:
        result = finish(client, start(client, "介绍项目后端实现", engine="model", intent="analysis"))
    assert len(sent) == 3 and result["tokens"] == 600
    assert all(set(req) <= {"model", "messages", "tools"} for req in sent)
    assert sent[1]["messages"][1:] == sent[2]["messages"][1:]
    assert sent[2]["tools"] == sent[1]["tools"]
    assert "未完成的长文本" not in str(sent[2])
    assert sum(e["kind"] == "tool" for e in result["events"]) == 1
    if again:
        assert result["status"] == "failed" and "未完成的长文本" in result["events"][-1]["text"]
        assert not any(e["kind"] == "answer" for e in result["events"])
    else:
        assert result["status"] == "done" and result["events"][-1]["text"] == "分析完成"
