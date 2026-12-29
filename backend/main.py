import asyncio
import hashlib
import json
import shutil
import subprocess
import time
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import agent, engine
from .store import Store
from .verify import verify
from .workspace import clone, patch, validate


class ModelConfig(BaseModel):
    model: str = Field(min_length=1, max_length=150)
    url: str = Field(min_length=1, max_length=400)
    key: str = Field(default="", max_length=2048)


class Repo(BaseModel):
    name: str = Field(default="", max_length=120)
    branch: str = ""
    url: str = ""
    files: dict[str, str] = Field(default_factory=dict)


class NewTask(BaseModel):
    engine: Literal["model", "local"] = "local"
    intent: Literal["auto", "analysis", "code", "qa", "review", "plan", "inspect", "sync"] = "auto"
    repo: str
    text: str = Field(min_length=1, max_length=5000)


class Action(BaseModel):
    action: Literal["approve", "revise", "follow", "cancel"]
    version: int
    text: str = Field(default="", max_length=5000)


def create_app(root=Path(".lite"), transport=None):
    env_path = Path.cwd() / ".env"
    settings = engine.config(env_path)
    app = FastAPI()
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])

    @app.middleware("http")
    async def local_only(req: Request, call_next):
        if req.method != "GET":
            origin = req.headers.get("origin")
            if origin and origin != "http://" + req.headers["host"]:
                return PlainTextResponse("Origin rejected", 403)
            if req.headers.get("content-type", "").split(";")[0] != "application/json":
                return PlainTextResponse("JSON required", 415)
        return await call_next(req)

    store = Store(root)
    jobs = {}

    def get(key):
        task = store.get(key)
        if not task:
            raise HTTPException(404, "找不到任务")
        return task

    async def run(task, action, config):
        def emit(kind, text, **extra):
            store.event(task, kind, text, **extra)

        try:
            files = store.snapshot(task)
            base = store.files(task["repo"])
            planning = action != "approve" and task["intent"] in ("code", "plan")
            emit("step", "读取工作区 · " + str(len(files)) + " 个文件")
            if task["intent"] == "sync":
                remote = store.remote(task["repo"])
                if not remote:
                    raise ValueError("本地快照没有远程地址，请重新导入文件夹")
                if files != base:
                    raise ValueError("此任务有未导出的潜在变更，请新建任务后同步仓库")
                emit("step", "从远程仓库获取最新快照")
                name, branch, fresh = await asyncio.to_thread(clone, *remote)
                validate(fresh)
                if fresh != base:
                    task["repo"] = uuid4().hex
                    store.add_repo(task["repo"], name, branch, fresh, remote[0])
                    files = fresh
                    message = "已切换到最新快照，历史任务的仓库副本保留。"
                else:
                    message = "仓库已是最新版本。"
            elif task["engine"] == "model" and task["intent"] != "inspect":
                message = await engine.generate(
                    task,
                    files,
                    action,
                    store.events(task["id"]),
                    patch(base, files),
                    base,
                    config,
                    emit,
                    transport,
                )
            elif action == "approve":
                message = agent.implement(files)
            elif planning:
                if task["repo"] != "demo" or not any(
                    w in task["request"] for w in ("数量", "负数", "购物车", "quantity")
                ):
                    raise ValueError("本地模式支持分析仓库和示例数量修复。自定义编码任务请先配置模型。")
                message = agent.plan(task)
            else:
                message = agent.offline(task, files)
            if planning:
                task["plan"] = message
                task["version"] += 1
                emit("plan", message, version=task["version"])
                task["status"] = "waiting"
            else:
                if action == "approve":
                    if files == store.snapshot(task):
                        raise ValueError("没有产生新的代码变更，请检查方案和工具记录。")
                    emit("step", "检查测试环境")
                    task["verification"], log = await verify(
                        files, task["repo"] == "demo" and task["engine"] == "local"
                    )
                    emit("test", log, status=task["verification"])
                emit("answer", message)
                task["status"] = "done"
            store.save(task, files if action == "approve" or task["intent"] == "sync" else None)
        except asyncio.CancelledError:
            task["status"] = "cancelled"
            emit("step", "任务已取消，未保存本轮改动")
            store.save(task)
        except Exception as exc:  # noqa: BLE001 - persist a terminal state for every background job
            emit(
                "error",
                str(exc) if type(exc) is ValueError else "执行失败，请检查模型连接、响应格式与工作区",
            )
            task["status"] = "failed"
            store.save(task)
        finally:
            jobs.pop(task["id"], None)

    def launch(task, action, text):
        if task["engine"] == "model" and not (settings["model"] and settings["url"]):
            raise HTTPException(400, "模型尚未配置")
        if task["engine"] == "model":
            provider = hashlib.sha256(settings["url"].encode()).hexdigest()
            if (
                task.get("provider", provider) != provider
                or task.get("model", settings["model"]) != settings["model"]
            ):
                raise HTTPException(409, "此任务的模型配置已改变，请恢复原配置或新建任务")
            task.update(provider=provider, model=settings["model"])
        task.update(status="running", updated=time.time())
        store.save(task)
        store.event(task, "user", text)
        jobs[task["id"]] = asyncio.create_task(run(task, action, settings.copy()))
        return {"id": task["id"]}

    @app.post("/api/tasks")
    async def start(req: NewTask):
        if store.files(req.repo) is None or not req.text.strip():
            raise HTTPException(400, "请选择仓库并填写需求")
        task = {
            "id": uuid4().hex,
            "title": req.text[:60],
            "repo": req.repo,
            "version": 0,
            "plan": "",
            "request": req.text,
            "intent": agent.classify(req.text) if req.intent == "auto" else req.intent,
            "tokens": 0,
            "engine": req.engine,
            "verification": "",
        }
        return launch(task, "start", req.text)

    @app.post("/api/tasks/{key}")
    async def respond(key: str, req: Action):
        task = get(key)
        if req.action == "cancel":
            if key in jobs:
                jobs[key].cancel()
            elif task["status"] == "waiting":
                task["status"] = "cancelled"
                store.event(task, "step", "已取消方案")
                store.save(task)
            return {"id": key}
        if req.action == "follow":
            if task["status"] in ("waiting", "running") or not req.text.strip():
                raise HTTPException(409, "请先完成当前步骤")
            task.update(request=req.text, intent=agent.classify(req.text), plan="")
            return launch(task, "follow", req.text)
        if task["status"] != "waiting" or req.version != task["version"]:
            raise HTTPException(409, "方案已更新或已执行，请刷新后重试")
        if req.action == "revise":
            if not req.text.strip():
                raise HTTPException(400, "请填写修改意见")
            task["request"] += "\n补充要求：" + req.text
        return launch(task, req.action, req.text or f"批准方案 V{req.version}")

    @app.get("/api/tasks/{key}")
    async def detail(key: str):
        task = get(key)
        return dict(
            **task, events=store.events(key), diff=patch(store.files(task["repo"]), store.snapshot(task))
        )

    @app.get("/api/tasks/{key}/events")
    async def events(key: str, after: int = 0):
        get(key)

        async def stream(cursor):
            while True:
                active = get(key)["status"] == "running"
                for event in store.events(key, cursor):
                    cursor = event["id"]
                    yield f"id: {cursor}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"
                if not active:
                    yield "event: end\ndata: {}\n\n"
                    return
                await asyncio.sleep(0.1)

        return StreamingResponse(
            stream(after),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/api/model")
    async def configure(req: ModelConfig):
        try:
            dest = urlsplit(req.url)
            if (
                not dest.hostname
                or dest.username
                or dest.query
                or dest.fragment
                or dest.scheme not in ("https", "http")
            ):
                raise ValueError()
            if dest.scheme == "http" and dest.hostname not in ("127.0.0.1", "localhost", "::1"):
                raise ValueError()
            if req.key and not all(33 <= ord(c) <= 126 for c in req.key):
                raise ValueError()
        except ValueError:
            raise HTTPException(400, "检查服务地址与密钥，非本机地址必须使用 HTTPS")
        if req.url.rstrip("/") == engine.DEEPSEEK_URL and req.model == engine.DEEPSEEK_MODEL:
            try:
                await engine.save_deepseek(env_path, req.key, transport)
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from None
            except OSError:
                raise HTTPException(500, "无法保存项目配置，请检查 .env 文件权限") from None
        settings.update(model=req.model, url=req.url.rstrip("/"), key=req.key)
        return {"model": settings["model"]}

    @app.get("/api/state")
    async def state():
        return {
            "repos": store.repos(),
            "tasks": store.tasks(),
            "model": settings["model"] if settings["url"] else "",
            "budget": settings["budget"],
            "docker": bool(shutil.which("docker")),
        }

    @app.post("/api/repos")
    async def add(req: Repo):
        name, branch, files = req.name, "local", req.files
        try:
            if req.url:
                name, branch, files = await asyncio.to_thread(clone, req.url, req.branch)
            if not name.strip():
                raise ValueError("请填写仓库名称")
            validate(files)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        except (OSError, subprocess.SubprocessError):
            raise HTTPException(400, "拉取失败，请检查网络、仓库地址和分支")
        key = uuid4().hex
        store.add_repo(key, name, branch, files, req.url)
        return {"id": key}

    @app.get("/api/tasks/{key}/patch")
    async def download(key: str):
        data = await detail(key)
        return PlainTextResponse(
            data["diff"], headers={"Content-Disposition": 'attachment; filename="lite.patch"'}
        )

    dist = Path(__file__).resolve().parents[1] / "frontend" / "dist"
    if dist.is_dir():
        app.mount("/", StaticFiles(directory=dist, html=True))
    return app
