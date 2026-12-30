import asyncio
import shutil
import subprocess
from functools import partial
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .agent.events import stream_events
from .agent.runtime import TaskError, TaskRuntime, can_resume
from .models import deepseek
from .models.base import open_model
from .models.config import config
from .store import Store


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
    repo: str = ""
    text: str = Field(min_length=1, max_length=5000)


class Action(BaseModel):
    action: Literal["approve", "revise", "follow", "cancel", "resume"]
    version: int
    text: str = Field(default="", max_length=5000)


def create_app(root=Path(".lite"), transport=None):
    env_path = Path.cwd() / ".env"
    settings = config(env_path)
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
    runtime = TaskRuntime(store, settings, partial(open_model, transport=transport))

    @app.exception_handler(TaskError)
    async def task_error(req: Request, exc: TaskError):
        return JSONResponse({"detail": str(exc)}, status_code=exc.status_code)

    @app.post("/api/tasks")
    async def start(req: NewTask):
        return runtime.start(**req.model_dump())

    @app.post("/api/tasks/{key}")
    async def respond(key: str, req: Action):
        return runtime.respond(key, **req.model_dump())

    @app.get("/api/tasks/{key}")
    async def detail(key: str):
        task = runtime.get(key)
        history = store.events(key)
        return dict(
            **task,
            events=history,
            can_resume=can_resume(task, history),
            diff=await asyncio.to_thread(store.workspaces.diff, task),
        )

    @app.get("/api/tasks/{key}/events")
    async def events(key: str, after: int = 0):
        runtime.get(key)

        return StreamingResponse(
            stream_events(store, key, after),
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
        if req.url.rstrip("/") == deepseek.DEEPSEEK_URL and req.model == deepseek.DEEPSEEK_MODEL:
            try:
                await deepseek.save_deepseek(env_path, req.key, transport)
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
            "docker": bool(shutil.which("docker")),
        }

    @app.post("/api/repos")
    async def add(req: Repo):
        key = uuid4().hex
        try:
            if req.url:
                await asyncio.to_thread(store.add_remote, key, req.url, req.branch)
            else:
                if not req.name.strip():
                    raise ValueError("请填写仓库名称")
                await asyncio.to_thread(store.add_repo, key, req.name, "local", req.files, "")
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        except (OSError, subprocess.SubprocessError):
            raise HTTPException(400, "拉取失败，请检查网络、仓库地址和分支")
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
