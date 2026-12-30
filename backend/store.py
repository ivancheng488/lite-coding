import json
import sqlite3
from contextlib import closing
from uuid import uuid4

from .agent.payload import has_tool_markup
from .git_workspace import Workspaces, child
from .workspace import validate

# Older databases retain the retired built-in snapshot and its history on disk.
LEGACY_REPO_ID = "demo"


class Store:
    def __init__(self, root):
        root.mkdir(parents=True, exist_ok=True)
        self.path = root / "tasks.db"
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS repos(id TEXT PRIMARY KEY, name TEXT, branch TEXT, files TEXT);
                CREATE TABLE IF NOT EXISTS remotes(repo TEXT PRIMARY KEY, url TEXT);
                CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY, summary TEXT, data TEXT, files TEXT);
                CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, task TEXT, data TEXT);
                CREATE INDEX IF NOT EXISTS by_task ON events(task, id);
            """)
        self.workspaces = Workspaces(root)
        self._migrate_snapshots()
        for row in self.tasks():
            if row["status"] == "running":
                task = self.get(row["id"])
                task["status"] = "failed"
                self.event(task, "error", "服务重启，任务已中断。")
                self.save(task)

    def _migrate_snapshots(self):
        """Back up once before replacing legacy JSON with Git references. Safe to resume."""
        repos = self.query("SELECT id FROM repos WHERE files IS NOT NULL AND id != ?", LEGACY_REPO_ID)
        tasks = [
            json.loads(row[0]) for row in self.query("SELECT summary FROM tasks WHERE files IS NOT NULL")
        ]
        tasks = [t for t in tasks if t["repo"] != LEGACY_REPO_ID]
        if not repos and not tasks:
            return
        backup = self.path.with_name(f"before-worktrees-{uuid4().hex}.db")
        with closing(sqlite3.connect(self.path)) as src, closing(sqlite3.connect(backup)) as dst:
            backup.chmod(0o600)
            src.backup(dst)
        for row in repos:
            key = row["id"]
            files = json.loads(self.query("SELECT files FROM repos WHERE id=?", key)[0][0])
            if not child(self.workspaces.repos, key).exists():
                self.workspaces.import_files(key, files)
            if self.workspaces.baseline(key) != files:
                raise ValueError("仓库迁移校验失败，原始快照已保留")
            self.query("UPDATE repos SET files=NULL WHERE id=?", key)
        for row in tasks:
            task = self.get(row["id"])
            files = json.loads(self.query("SELECT files FROM tasks WHERE id=?", task["id"])[0][0])
            validate(files)
            work = self.workspaces.checkout(task)
            try:
                for name, content in files.items():
                    if work.get(name) != content:
                        work[name] = content
                if work != files:
                    raise ValueError("任务迁移校验失败，原始快照已保留")
                if work.stage():
                    work.checkpoint()
                    task.update(workspace=work.root.name, revision=work.revision)
                self.save(task)
                if task.get("workspace"):
                    work.writable = False
            finally:
                if work.writable:
                    self.workspaces.discard(task["repo"], work)

    def query(self, sql, *args):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            return db.execute(sql, args).fetchall()

    def repos(self):
        return [
            dict(r)
            for r in self.query(
                "SELECT id,name,branch FROM repos WHERE id != ? ORDER BY rowid DESC", LEGACY_REPO_ID
            )
        ]

    def has_repo(self, repo):
        return repo != LEGACY_REPO_ID and bool(self.query("SELECT 1 FROM repos WHERE id=?", repo))

    def files(self, repo):
        return self.workspaces.baseline(repo) if self.has_repo(repo) else None

    def remote(self, repo):
        rows = self.query("SELECT url,branch FROM remotes JOIN repos ON repo=id WHERE repo=?", repo)
        return tuple(rows[0]) if rows else None

    def add_repo(self, key, name, branch, files, url):
        self.workspaces.import_files(key, files)
        self._register(key, name, branch, url)

    def add_remote(self, key, url, branch, previous=None):
        info = self.workspaces.import_remote(key, url, branch, previous)
        if not info:
            return False
        self._register(key, *info, url)
        return True

    def _register(self, key, name, branch, url):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT INTO repos VALUES (?,?,?,NULL)", (key, name, branch))
            if url:
                db.execute("INSERT INTO remotes VALUES (?,?)", (key, url))

    def _task_rows(self, *, key=None):
        # Older releases could persist a malformed tool request as a completed answer.
        # Project the corrected status without rewriting historical task data.
        column = "summary" if key is None else "data"
        where = "ORDER BY t.rowid DESC" if key is None else "WHERE t.id=?"
        rows = self.query(
            f"""SELECT t.{column}, (SELECT data FROM events WHERE task=t.id ORDER BY id DESC LIMIT 1)
                FROM tasks t {where}""",
            *(() if key is None else (key,)),
        )
        for raw, last in rows:
            task = json.loads(raw)
            if task["repo"] == LEGACY_REPO_ID:
                continue
            if task["status"] == "done" and last:
                event = json.loads(last)
                if event["kind"] == "answer" and has_tool_markup(event["text"]):
                    task["status"] = "failed"
            yield task

    def tasks(self):
        return list(self._task_rows())

    def get(self, key):
        return next(self._task_rows(key=key), None)

    def snapshot(self, task):
        return self.workspaces.view(task)

    def save(self, task):
        summary = {k: task[k] for k in ("id", "title", "repo", "status", "updated")}
        self.query(
            """INSERT INTO tasks VALUES (?,?,?,NULL)
               ON CONFLICT(id) DO UPDATE SET summary=excluded.summary,data=excluded.data,files=NULL""",
            task["id"],
            json.dumps(summary),
            json.dumps(task),
        )

    def event(self, task, kind, text, **extra):
        data = dict(kind=kind, text=text, **extra)
        self.query(
            "INSERT INTO events(task,data) VALUES (?,?)",
            task["id"],
            json.dumps(data, ensure_ascii=False),
        )

    def events(self, key, after=0):
        events = [
            dict(id=r[0], **json.loads(r[1]))
            for r in self.query(
                "SELECT id,data FROM events WHERE task=? AND id>? ORDER BY id", key, after
            )
        ]
        for event in events:
            if event["kind"] == "answer" and has_tool_markup(event["text"]):
                event.update(kind="error", text="这次回复只返回了无效的工具指令。请重新发送原问题。")
        return events
