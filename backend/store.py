import json
import sqlite3
from contextlib import closing

from .workspace import DEMO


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
            db.execute(
                "INSERT OR IGNORE INTO repos VALUES ('demo', 'tiny-cart', 'main', ?)",
                (json.dumps(DEMO),),
            )
        for row in self.tasks():
            if row["status"] == "running":
                task = self.get(row["id"])
                task["status"] = "failed"
                self.event(task, "error", "服务重启，任务已中断。")
                self.save(task)

    def query(self, sql, *args):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            return db.execute(sql, args).fetchall()

    def repos(self):
        return [dict(r) for r in self.query("SELECT id,name,branch FROM repos ORDER BY rowid DESC")]

    def files(self, repo):
        rows = self.query("SELECT files FROM repos WHERE id=?", repo)
        return json.loads(rows[0][0]) if rows else None

    def remote(self, repo):
        rows = self.query("SELECT url,branch FROM remotes JOIN repos ON repo=id WHERE repo=?", repo)
        return tuple(rows[0]) if rows else None

    def add_repo(self, key, name, branch, files, url):
        self.query("INSERT INTO repos VALUES (?,?,?,?)", key, name, branch, json.dumps(files))
        if url:
            self.query("INSERT INTO remotes VALUES (?,?)", key, url)

    def tasks(self):
        return [json.loads(r[0]) for r in self.query("SELECT summary FROM tasks ORDER BY rowid DESC")]

    def get(self, key):
        rows = self.query("SELECT data FROM tasks WHERE id=?", key)
        return json.loads(rows[0][0]) if rows else None

    def snapshot(self, task):
        row = self.query("SELECT files FROM tasks WHERE id=?", task["id"])[0]
        return json.loads(row[0]) if row[0] else self.files(task["repo"])

    def save(self, task, files=None):
        summary = {k: task[k] for k in ("id", "title", "repo", "status", "updated")}
        self.query(
            """INSERT INTO tasks VALUES (?,?,?,?)
                      ON CONFLICT(id) DO UPDATE SET summary=excluded.summary,data=excluded.data,
                      files=coalesce(excluded.files,tasks.files)""",
            task["id"],
            json.dumps(summary),
            json.dumps(task),
            json.dumps(files) if files is not None else None,
        )

    def event(self, task, kind, text, **extra):
        data = dict(kind=kind, text=text, **extra)
        self.query(
            "INSERT INTO events(task,data) VALUES (?,?)",
            task["id"],
            json.dumps(data, ensure_ascii=False),
        )

    def events(self, key, after=0):
        return [
            dict(id=r[0], **json.loads(r[1]))
            for r in self.query(
                "SELECT id,data FROM events WHERE task=? AND id>? ORDER BY id", key, after
            )
        ]
