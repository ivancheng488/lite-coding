"""Exercise automatic routing over the real API with a scripted model."""

import json

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.agent.intent import ROUTER
from backend.main import create_app


@pytest.fixture
def app_client(tmp_path, monkeypatch):
    monkeypatch.setenv("LITE_MODEL", "test-model")
    monkeypatch.setenv("LITE_BASE_URL", "http://localhost:1234/v1")
    prompts, replies = [], []

    def respond(req):
        prompts.append(json.loads(req.content))
        msg = replies.pop(0)
        if isinstance(msg, str):
            msg = {"content": msg}
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"role": "assistant", **msg}}],
                "usage": {"total_tokens": 123},
            },
        )

    with TestClient(create_app(tmp_path, transport=httpx.MockTransport(respond))) as client:
        repo = client.post(
            "/api/repos", json={"name": "secret-project", "files": {"private.py": "SECRET"}}
        ).json()["id"]
        yield client, repo, prompts, replies


def submit(client, text, repo="", path=None, **fields):
    if path is None:
        res = client.post("/api/tasks", json={"repo": repo, "engine": "model", "text": text, **fields})
        path = "/api/tasks/" + res.raise_for_status().json()["id"]
    else:
        client.post(
            path, json={"action": "follow", "text": text, "version": 0, **fields}
        ).raise_for_status()
    assert "event: end" in client.get(path + "/events").text
    return client.get(path).raise_for_status().json()


@pytest.mark.parametrize(
    "text", ["今天天气怎么样？", "你是谁", "帮我规划一下周末", "修复这个词是什么意思？", "sync"]
)
def test_all_free_text_is_routed_with_no_repository_access(app_client, monkeypatch, text):
    client, repo, prompts, replies = app_client

    def no_workspace(*args):
        pytest.fail("chat must not open the repository")

    monkeypatch.setattr("backend.store.Store.snapshot", no_workspace)
    replies.append('{"intent":"chat","answer":"由模型直接回答"}')
    task = submit(client, text, repo)
    assert task["status"] == "done" and task["tokens"] == 123 and task["intent"] == "chat"
    assert task["events"][-1]["text"] == "由模型直接回答"
    assert len(prompts) == 1 and "tools" not in prompts[0]
    assert prompts[0]["messages"][0]["content"] == ROUTER
    assert json.loads(prompts[0]["messages"][1]["content"])["message"] == text
    assert "private.py" not in str(prompts) and "SECRET" not in str(prompts)


def test_no_repository_required_for_chat(app_client):
    client, _, prompts, replies = app_client
    replies.extend(['{"intent":"chat","answer":"我无法查询实时天气。"}', '{"intent":"code"}'])
    task = submit(client, "今天天气怎么样")
    assert "实时天气" in task["events"][-1]["text"] and not task["repo"]
    next_task = submit(client, "帮我开发天气页面", path="/api/tasks/" + task["id"])
    assert "选择或导入仓库" in next_task["events"][-1]["text"]
    assert len(prompts) == 2 and not next_task["plan"]


def test_pending_plan_survives_side_chat_and_bad_classification(app_client):
    client, repo, prompts, replies = app_client
    replies.extend(
        [
            '{"intent":"code"}',
            "修改登录页",
            '{"intent":"chat","answer":"没有实时天气数据"}',
            "bad-json",
            '{"intent":"plan"}',
            "增加测试",
        ]
    )
    task = submit(client, "点完登录啥反应也没有，处理一下", repo)
    assert task["status"] == "waiting" and task["tokens"] == 246
    assert "tools" not in prompts[0] and "private.py" not in str(prompts[0])
    assert {tool["function"]["name"] for tool in prompts[1]["tools"]} == {"list_files", "read", "search"}
    path = "/api/tasks/" + task["id"]
    for index, text in enumerate(["今天天气怎么样", "不清楚"], 3):
        after = submit(client, text, path=path, action="revise", version=1)
        for field in ("status", "version", "plan", "request", "intent"):
            assert after[field] == task[field]
        assert after["tokens"] == index * 123 and len(prompts) == index
        assert "修改登录页" not in str(prompts[-1]) and "tools" not in prompts[-1]
    updated = submit(client, "增加测试", path=path, action="revise", version=1)
    assert updated["version"] == 2 and updated["tokens"] == 738
    assert "天气" not in str(prompts[-1])


@pytest.mark.parametrize(
    "reply",
    [
        '{"intent":"approve"}',
        '{"intent":"sync"}',
        '{"intent":"code","extra":1}',
        '{"intent":"chat"}',
        "not-json",
        {"tool_calls": [{"id": "bad"}]},
    ],
)
def test_invalid_route_cannot_grant_actions(app_client, reply):
    client, repo, prompts, replies = app_client
    replies.append(reply)
    task = submit(client, "需要支持删除任务功能", repo)
    assert task["status"] == "failed" and task["tokens"] == 123
    assert len(prompts) == 1 and not task.get("workspace") and not task["plan"]
    assert not any(e["kind"] == "tool" for e in task["events"])


def test_local_mode_requires_an_explicit_operation(app_client):
    client, repo, prompts, _ = app_client
    response = client.post("/api/tasks", json={"repo": repo, "text": "分析这个项目"})
    assert response.status_code == 400 and "模型" in response.json()["detail"]
    task = submit(client, "随意的标签", repo, engine="local", intent="inspect")
    assert "private.py" in task["events"][-1]["text"] and not prompts


def test_same_input_follows_model_decision(app_client):
    client, repo, prompts, replies = app_client
    replies.extend(['{"intent":"chat","answer":"想让我改哪里？"}', '{"intent":"code"}', "修改提交按钮"])
    first = submit(client, "改一下", repo)
    second = submit(client, "改一下", repo)
    assert first["status"] == "done" and first["intent"] == "chat"
    assert second["status"] == "waiting" and second["intent"] == "code"
    assert prompts[0] == prompts[1] and "tools" in prompts[2]
