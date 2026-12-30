import asyncio
import json

import pytest

from backend.git_workspace import git
from backend.store import Store
from backend.verify import NODE, PYTHON, SKIPPED, docker_args, verify


def test_worktrees_are_independent_and_discard_is_local(tmp_path):
    store = Store(tmp_path)
    source = {"src/main.py": "x = 1\n", "note.txt": "你好\r\n"}
    store.add_repo("repo", "local", "main", source, "")
    a, b = (store.workspaces.checkout({"repo": "repo", "id": key}) for key in ("a", "b"))
    assert (a.root / ".git").is_file()
    assert a.root != b.root
    assert a["note.txt"] == "你好\r\n"
    a["src/main.py"] = "x = 2\n"
    a["new.txt"] = "new"
    assert a.stage()
    assert "+x = 2" in a.pending_diff()
    assert "new.txt" in a.pending_status()
    a.checkpoint()
    assert b["src/main.py"] == source["src/main.py"]
    assert "new.txt" not in b
    assert store.files("repo") == source
    assert store.query("SELECT files FROM repos")[0][0] is None
    b["src/main.py"] = "draft"
    store.workspaces.discard("repo", b)
    assert not b.root.exists() and a.root.exists()
    task = {"id": "a", "repo": "repo", "workspace": a.root.name, "revision": a.revision}
    next_tree = store.workspaces.checkout(task)
    assert next_tree["src/main.py"] == "x = 2\n"
    assert "new.txt" in store.workspaces.diff(task)
    assert git(a.root, "status", "--porcelain") == b""


def test_old_snapshots_migrate_once_without_losing_pending_diff(tmp_path):
    store = Store(tmp_path)
    base = {"module.py": "x = 1\n"}
    changed = {"module.py": "x = 2\n", "b.txt": "new\n"}
    task = {"id": "task", "repo": "old", "status": "done", "updated": 1, "title": "task"}
    store.query("INSERT INTO repos VALUES (?,?,?,?)", "old", "sample", "main", json.dumps(base))
    store.query(
        "INSERT INTO tasks VALUES (?,?,?,?)",
        "task",
        json.dumps(task),
        json.dumps(task),
        json.dumps(changed),
    )
    store.event(task, "user", "hello")
    migrated = Store(tmp_path)
    saved = migrated.get("task")
    assert migrated.files("old") == base
    assert migrated.snapshot(saved) == changed
    assert "+x = 2" in migrated.workspaces.diff(saved)
    assert migrated.events("task")[0]["text"] == "hello"
    assert migrated.query("SELECT files FROM tasks")[0][0] is None
    assert Store(tmp_path).get("task") == saved
    assert len(list(tmp_path.glob("before-worktrees-*.db"))) == 1


def test_reject_link_and_unapproved_write(tmp_path):
    store = Store(tmp_path)
    store.add_repo("repo", "test", "main", {"a.txt": "a"}, "")
    base = store.files("repo")
    with pytest.raises(ValueError):
        base["a.txt"] = "no"
    work = store.workspaces.checkout({"id": "t", "repo": "repo"})
    (work.root / "link").symlink_to(tmp_path)
    for path in ("link/out", "../out", ".git/config", ".env", "A.txt"):
        with pytest.raises(ValueError):
            work[path] = "no"
    assert not (tmp_path / "out").exists()


def test_command_allowlist_and_docker_restrictions(tmp_path):
    with pytest.raises(ValueError):
        asyncio.run(verify({}, "echo hello"))
    cmd = docker_args(tmp_path, "test", NODE)
    assert "--network=none" in cmd and "--read-only" in cmd
    assert "--cap-drop=ALL" in cmd and "--pull=never" in cmd
    assert "--user=65534:65534" in cmd and cmd[-2:] == ["node", "--test"]


@pytest.mark.parametrize("command", [PYTHON, NODE])
def test_missing_docker_skips_without_export_or_execution(monkeypatch, command):
    from unittest.mock import AsyncMock

    runner = AsyncMock()
    monkeypatch.setattr("backend.verify.shutil.which", lambda name: None)
    monkeypatch.setattr("backend.verify.execute", runner)
    status, log = asyncio.run(verify({}, command))
    assert status == SKIPPED and "Docker" in log
    runner.assert_not_awaited()


def test_missing_image_does_not_fall_back_to_host(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock

    store = Store(tmp_path)
    store.add_repo("repo", "test", "main", {"test_app.py": "pass"}, "")
    runner = AsyncMock(return_value=(SKIPPED, "missing image"))
    monkeypatch.setattr("backend.verify.shutil.which", lambda name: "/bin/docker")
    monkeypatch.setattr("backend.verify.execute", runner)
    status, log = asyncio.run(verify(store.files("repo"), PYTHON))
    assert status == SKIPPED and "missing image" in log
    runner.assert_awaited_once()
    assert "python:3.12-slim" in runner.await_args.args[0]


def test_remote_checkout_and_sync_preserve_history(tmp_path, monkeypatch):
    from backend import git_workspace

    src = tmp_path / "source"
    src.mkdir()
    git(src, "init", "-q")
    (src / "app.py").write_text("x = 1\n")
    (src / "binary").write_bytes(b"\x00")
    (src / "link").symlink_to(src / "app.py")
    (src / ".env").write_text("test fixture")
    git(src, "add", ".")
    git(src, "commit", "-qm", "original")

    def local_clone(cwd, *args, **kwargs):
        if args[0] == "clone":
            import subprocess

            return subprocess.run(
                ["git", "clone", "--no-checkout", "--quiet", str(src), args[-1]], cwd=cwd, check=True
            ).returncode
        return git(cwd, *args, **kwargs)

    monkeypatch.setattr(git_workspace, "git", local_clone)
    db = Store(tmp_path / "db")
    url = "https://github.com/example/project"
    assert db.add_remote("r1", url, "")
    assert db.files("r1") == {"app.py": "x = 1\n"}
    assert not db.add_remote("unchanged", url, "", "r1")
    (src / "app.py").write_text("x = 2\n")
    git(src, "commit", "-qam", "update")
    assert db.add_remote("r2", url, "", "r1")
    assert db.files("r2")["app.py"] == "x = 2\n"
    assert db.files("r1")["app.py"] == "x = 1\n"


def test_timeout_is_bounded_and_reported(monkeypatch):
    import sys

    from backend.verify import execute

    monkeypatch.setattr("backend.verify.TIMEOUT", 0.1)
    status, log = asyncio.run(execute([sys.executable, "-I", "-c", "import time; time.sleep(20)"]))
    assert status == "超时" and "0.1" in log


@pytest.mark.parametrize(
    "host,cli,stderr,message",
    [
        ("github.com", "/opt/Git Hub/gh", b"Authentication failed", "读取权限"),
        ("github.com", None, b"could not read Username: terminal prompts disabled", "gh auth login"),
        ("gitee.com", "/opt/gh", b"could not read Username", "公开仓库"),
        ("github.com", None, b"Remote branch typo not found in upstream origin", "分支"),
        ("github.com", None, b"Could not resolve host: github.com", "网络"),
    ],
)
def test_remote_import_auth_and_errors(tmp_path, monkeypatch, host, cli, stderr, message):
    import shutil
    import subprocess

    from backend.git_workspace import Workspaces

    def clone(cmd, *, env, **kwargs):
        prefix = cmd[: cmd.index("clone")]
        assert "http.followRedirects=false" in prefix
        assert env["GIT_TERMINAL_PROMPT"] == "0"
        assert "GH_TOKEN" not in env and "GITHUB_TOKEN" not in env
        helpers = [arg for arg in cmd if "git-credential" in arg]
        if host == "github.com" and cli:
            assert helpers == [
                "credential.https://github.com.helper=!'/opt/Git Hub/gh' auth git-credential"
            ]
            assert helpers[0] in prefix
            assert env["GH_CONFIG_DIR"]
        else:
            assert not helpers and "GH_CONFIG_DIR" not in env
        raise subprocess.CalledProcessError(128, cmd, stderr=stderr + b" sensitive-details")

    monkeypatch.setenv("GH_TOKEN", "fixture")
    monkeypatch.setenv("GITHUB_TOKEN", "fixture")
    monkeypatch.setattr(shutil, "which", lambda *args, **kwargs: cli)
    monkeypatch.setattr(subprocess, "run", clone)
    with pytest.raises(ValueError, match=message) as error:
        Workspaces(tmp_path).import_remote("repo", f"https://{host}/owner/project", "typo")
    assert "sensitive-details" not in str(error.value)
    assert not list((tmp_path / "repos").iterdir())
