import pytest
from fastapi.testclient import TestClient

from backend.main import create_app


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path)) as session:
        yield session


def start(client, text="修复购物车负数数量问题", **extra):
    res = client.post("/api/tasks", json={"repo": "demo", "text": text, **extra})
    assert res.status_code == 200, res.text
    return "/api/tasks/" + res.json()["id"]


def finish(client, path):
    stream = client.get(path + "/events")
    assert stream.headers["content-type"].startswith("text/event-stream")
    assert "event: end" in stream.text
    return client.get(path).json()


def test_only_current_approved_plan_may_edit(client):
    path = start(client)
    first = finish(client, path)
    assert first["status"] == "waiting"
    assert first["diff"] == ""
    assert client.post(
        path, json={"text": "也要拒绝零数量", "action": "revise", "version": 1}
    ).is_success
    second = finish(client, path)
    assert second["version"] == 2 and "零数量" in second["plan"]
    assert client.post(path, json={"action": "approve", "version": 1}).status_code == 409
    assert client.get(path).json()["diff"] == ""
    assert client.post(path, json={"action": "approve", "version": 2}).is_success
    result = finish(client, path)
    assert result["status"] == "done"
    assert "+    if quantity <= 0:" in result["diff"]
    assert client.post(path, json={"action": "approve", "version": 2}).status_code == 409


def test_import_and_analyze_snapshot(client):
    for filename in ("../secret", ".git/hooks/post-checkout", ".env", "x/../y", "/tmp/b", "a\\b"):
        res = client.post("/api/repos", json={"name": "sample", "files": {filename: "abc"}})
        assert res.status_code == 400
    key = client.post("/api/repos", json={"name": "sample", "files": {"app.py": "print(123)"}}).json()[
        "id"
    ]
    path = start(client, "分析项目结构", repo=key)
    result = finish(client, path)
    assert "app.py" in result["events"][-1]["text"]
    assert result["diff"] == ""
    assert result["status"] == "done"
    assert client.post(path, json={"action": "approve", "version": 0}).status_code == 409


def test_model_can_edit_only_after_approval_and_records_usage(tmp_path, monkeypatch):
    import json

    import httpx

    monkeypatch.setenv("LITE_MODEL", "test-coder")
    monkeypatch.setenv("LITE_BASE_URL", "http://localhost:1234/v1")
    answers = iter(
        [
            {"content": "检查数量"},
            {
                "tool_calls": [
                    {
                        "id": "step1",
                        "type": "function",
                        "function": {
                            "name": "edit",
                            "arguments": json.dumps(
                                {
                                    "path": "cart.py",
                                    "before": "return price * quantity",
                                    "after": "return price * max(0, quantity)",
                                }
                            ),
                        },
                    }
                ]
            },
            {"content": "完成"},
        ]
    )

    def respond(request):
        payload = json.loads(request.content)
        if not any(msg["role"] == "tool" for msg in payload["messages"]):
            observed.append({t["function"]["name"] for t in payload["tools"]})
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"role": "assistant", **next(answers)}}],
                "usage": {"prompt_tokens": 80, "completion_tokens": 10},
            },
        )

    observed = []
    with TestClient(create_app(tmp_path, transport=httpx.MockTransport(respond))) as session:
        path = start(session, engine="model")
        assert finish(session, path)["status"] == "waiting"
        session.post(path, json={"action": "approve", "version": 1})
        result = finish(session, path)
        assert "edit" not in observed[0] and "edit" in observed[1]
        assert "+    return price * max(0, quantity)" in result["diff"]
        assert result["tokens"] == 270


def test_offline_example_is_verified_and_can_be_reviewed(client):
    path = start(client)
    finish(client, path)
    client.post(path, json={"action": "approve", "version": 1})
    data = finish(client, path)
    assert data["verification"] == "示例测试通过"
    assert client.post(path, json={"action": "follow", "version": 1, "text": "审查代码"}).is_success
    reviewed = finish(client, path)
    assert reviewed["diff"] == data["diff"]
    assert "示例检查通过" in reviewed["events"][-1]["text"]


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


def test_export_is_applicable_by_git(client, tmp_path):
    import subprocess

    from backend.workspace import DEMO

    for name, text in DEMO.items():
        (tmp_path / name).write_text(text)
    path = start(client)
    finish(client, path)
    client.post(path, json={"action": "approve", "version": 1})
    finish(client, path)
    patch = client.get(path + "/patch").content
    subprocess.run(["git", "apply", "--check", "-"], cwd=tmp_path, input=patch, check=True)


@pytest.mark.parametrize("failure", ["permission", "budget", "cancel"])
def test_failed_or_cancelled_runs_cannot_change_a_snapshot(tmp_path, monkeypatch, failure):
    import asyncio

    import httpx

    monkeypatch.setenv("LITE_MODEL", "test-coder")
    monkeypatch.setenv("LITE_BASE_URL", "http://localhost:1234/v1")
    monkeypatch.setenv("LITE_TOKEN_BUDGET", "50")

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
                "usage": {"total_tokens": 51 if failure == "budget" else 25},
            },
        )

    with TestClient(create_app(tmp_path, transport=httpx.MockTransport(respond))) as session:
        path = start(session, "审查项目", engine="model")
        if failure == "cancel":
            session.post(path, json={"action": "cancel", "version": 0})
        result = finish(session, path)
        assert not result["diff"]
        assert result["status"] == ("cancelled" if failure == "cancel" else "failed")
        expected = {"permission": "越权", "budget": "预算", "cancel": "取消"}
        assert expected[failure] in result["events"][-1]["text"]


def test_sync_requires_a_remote_source(client):
    data = finish(client, start(client, "同步仓库"))
    assert data["status"] == "failed" and "远程" in data["events"][-1]["text"]


def test_reviewer_must_cite_existing_lines(tmp_path, monkeypatch):
    import json

    import httpx

    monkeypatch.setenv("LITE_MODEL", "test-coder")
    monkeypatch.setenv("LITE_BASE_URL", "http://localhost:1234/v1")

    def finding(line):
        args = {
            "path": "cart.py",
            "line": line,
            "severity": "medium",
            "title": "数量校验",
            "description": "负数可能使金额减少",
        }
        return {
            "id": str(line),
            "type": "function",
            "function": {"name": "report_finding", "arguments": json.dumps(args)},
        }

    messages = iter([{"tool_calls": [finding(900), finding(6)]}, {"content": "完成审查"}])

    def respond(request):
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"role": "assistant", **next(messages)}}],
                "usage": {"total_tokens": 100},
            },
        )

    with TestClient(create_app(tmp_path, transport=httpx.MockTransport(respond))) as session:
        result = finish(session, start(session, "审查代码", engine="model"))
        assert result["status"] == "done"
        findings = [e["finding"] for e in result["events"] if e["kind"] == "finding"]
        assert [f["line"] for f in findings] == [6]


def test_a_model_summary_does_not_prove_a_change(tmp_path, monkeypatch):
    import httpx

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
        path = start(session, engine="model")
        finish(session, path)
        session.post(path, json={"action": "approve", "version": 1})
        result = finish(session, path)
        assert result["status"] == "failed"
        assert "没有产生" in result["events"][-1]["text"]


def test_deepseek_preset_verifies_saves_and_survives_restart(tmp_path, monkeypatch):
    import json

    import httpx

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
        result = finish(session, start(session, "分析结构", engine="model"))
        assert result["status"] == "done" and test_key not in str(result)
        assert calls == ["/models", "/chat/completions"]


def test_analysis_finishes_before_repeated_exploration_exhausts_budget(tmp_path, monkeypatch):
    import json

    import httpx

    monkeypatch.setenv("LITE_BASE_URL", "http://localhost:1234/v1")
    monkeypatch.setenv("LITE_MODEL", "test-coder")
    monkeypatch.setenv("LITE_TOKEN_BUDGET", "60000")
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
        path = start(session, "分析这个项目的目录结构、技术栈和核心模块", repo=repo, engine="model")
        data = finish(session, path)
        assert data["status"] == "done", data["events"][-1]["text"]
        assert "Runner" in data["events"][-1]["text"] and not data["diff"]
        assert data["tokens"] == 8333 and len(prompts) == 3
        assert "src/core.py" in str(prompts[0]) and "httpx" in str(prompts[0])
        assert str(prompts[-1]).count("unique-observation") == 1


def test_analysis_with_little_budget_left_reserves_space_for_input_and_answer(tmp_path, monkeypatch):
    import json

    import httpx

    monkeypatch.setenv("LITE_BASE_URL", "http://localhost:1234/v1")
    monkeypatch.setenv("LITE_MODEL", "test-coder")
    monkeypatch.setenv("LITE_TOKEN_BUDGET", "60000")
    sent = []

    def respond(req):
        sent.append(json.loads(req.content))
        used = 53380 if len(sent) == 1 else 4200
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "分析完成"}}], "usage": {"total_tokens": used}},
        )

    with TestClient(create_app(tmp_path, transport=httpx.MockTransport(respond))) as session:
        path = start(session, "分析项目", engine="model")
        assert finish(session, path)["status"] == "done"
        session.post(path, json={"action": "follow", "text": "分析核心模块", "version": 0})
        data = finish(session, path)
        assert data["status"] == "done" and data["tokens"] == 57580
        assert not sent[-1].get("tools")
        assert "分析核心模块" in sent[-1]["messages"][1]["content"]
        size = sum(len(m["content"].encode()) for m in sent[-1]["messages"])
        assert size + sent[-1]["max_tokens"] < 6620


def test_missing_model_answer_still_counts_usage(tmp_path, monkeypatch):
    import httpx

    monkeypatch.setenv("LITE_MODEL", "test-coder")
    monkeypatch.setenv("LITE_BASE_URL", "http://localhost:1234/v1")

    def respond(request):
        return httpx.Response(200, json={"choices": [], "usage": {"total_tokens": 73}})

    with TestClient(create_app(tmp_path, transport=httpx.MockTransport(respond))) as session:
        result = finish(session, start(session, "解释购物车", engine="model"))
        assert result["status"] == "failed"
        assert result["tokens"] == 73
        assert result["events"][-1]["kind"] == "error"
        assert result["diff"] == ""


def test_reconnect_only_replays_events_after_cursor(client):
    import json

    path = start(client, "查看工作区")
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
    task = finish(client, start(client, "查看工作区", repo=response.json()["id"]))
    assert "1501 个文本文件" in task["events"][-1]["text"]
    assert client.post("/api/repos", json={"name": "empty", "files": {}}).status_code == 400


@pytest.mark.parametrize("count, size", [(1501, 1), (1, 9_000_000), (36, 250_000)])
def test_clone_text_files(monkeypatch, count, size):
    from subprocess import CompletedProcess

    from backend.workspace import clone

    sha = b"a" * 40
    names = [f"src/{i}.txt" for i in range(count)]
    length = str(size).encode()
    value = b"x" * size
    tree = b"".join(
        b"100644 blob " + sha + b" " + length + b"\t" + name.encode() + b"\0" for name in names
    )

    def git(cmd, **kwargs):
        if "cat-file" in cmd:
            assert kwargs["input"] == (sha + b"\n") * len(names)
            data = (sha + b" blob " + length + b"\n" + value + b"\n") * len(names)
        else:
            outputs = {"clone": b"", "rev-parse": b"main\n", "ls-tree": tree}
            data = next(data for key, data in outputs.items() if key in cmd)
        return CompletedProcess(cmd, 0, stdout=data)

    monkeypatch.setattr("backend.workspace.subprocess.run", git)
    _, _, files = clone("https://github.com/example/many-files", "main")
    assert files == dict.fromkeys(names, value.decode())


@pytest.mark.parametrize("count, size", [(1, 9_000_000), (36, 250_000)])
def test_large_text_import_preserves_contents(client, tmp_path, count, size):
    from backend.store import Store

    files = {f"file-{i}.txt": "a" * size for i in range(count)}
    response = client.post("/api/repos", json={"name": "large", "files": files})
    assert response.is_success, response.text
    assert Store(tmp_path).files(response.json()["id"]) == files
