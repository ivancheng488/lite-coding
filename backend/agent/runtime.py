"""Schedule task stages and commit workspace snapshots only on success."""

import asyncio
import hashlib
import time
from functools import partial
from uuid import uuid4

from ..verify import verify
from ..workspace import clone, validate
from . import offline
from .intent import classify
from .loop import generate


class TaskError(Exception):
    def __init__(self, status_code, detail):
        super().__init__(detail)
        self.status_code = status_code


class TaskRuntime:
    def __init__(self, store, settings, model_factory):
        self.store = store
        self.settings = settings
        self.model_factory = model_factory
        self.jobs = {}

    def get(self, key):
        task = self.store.get(key)
        if not task:
            raise TaskError(404, "找不到任务")
        return task

    def start(self, *, repo, text, intent, engine):
        if self.store.files(repo) is None or not text.strip():
            raise TaskError(400, "请选择仓库并填写需求")
        task = {
            "id": uuid4().hex,
            "title": text[:60],
            "repo": repo,
            "version": 0,
            "plan": "",
            "request": text,
            "intent": classify(text) if intent == "auto" else intent,
            "tokens": 0,
            "engine": engine,
            "verification": "",
        }
        return self._launch(task, "start", text)

    def respond(self, key, *, action, text, version):
        task = self.get(key)
        if action == "cancel":
            if key in self.jobs:
                self.jobs[key].cancel()
            elif task["status"] == "waiting":
                task["status"] = "cancelled"
                self.store.event(task, "step", "已取消方案")
                self.store.save(task)
            return {"id": key}
        if action == "follow":
            if task["status"] in ("waiting", "running") or not text.strip():
                raise TaskError(409, "请先完成当前步骤")
            task.update(request=text, intent=classify(text), plan="")
            return self._launch(task, "follow", text)
        if task["status"] != "waiting" or version != task["version"]:
            raise TaskError(409, "方案已更新或已执行，请刷新后重试")
        if action == "revise":
            if not text.strip():
                raise TaskError(400, "请填写修改意见")
            task["request"] += "\n补充要求：" + text
        return self._launch(task, action, text or f"批准方案 V{version}")

    def _launch(self, task, action, text):
        settings = self.settings
        if task["engine"] == "model" and not (settings["model"] and settings["url"]):
            raise TaskError(400, "模型尚未配置")
        if task["engine"] == "model":
            provider = hashlib.sha256(settings["url"].encode()).hexdigest()
            if (
                task.get("provider", provider) != provider
                or task.get("model", settings["model"]) != settings["model"]
            ):
                raise TaskError(409, "此任务的模型配置已改变，请恢复原配置或新建任务")
            task.update(provider=provider, model=settings["model"])
        task.update(status="running", updated=time.time())
        self.store.save(task)
        self.store.event(task, "user", text)
        self.jobs[task["id"]] = asyncio.create_task(self._run(task, action, settings.copy()))
        return {"id": task["id"]}

    async def _run(self, task, action, config):
        store = self.store
        emit = partial(store.event, task)
        try:
            files = store.snapshot(task)
            planning = action != "approve" and task["intent"] in ("code", "plan")
            emit("step", "读取工作区 · " + str(len(files)) + " 个文件")
            message = await self._execute(task, files, action, planning, config, emit)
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
            self.jobs.pop(task["id"], None)

    async def _execute(self, task, files, action, planning, config, emit):
        if task["intent"] == "sync":
            return await self._sync(task, files, emit)
        if task["engine"] == "model" and task["intent"] != "inspect":
            async with self.model_factory(config) as model:
                return await generate(
                    task,
                    files,
                    action,
                    self.store.events(task["id"]),
                    self.store.files(task["repo"]),
                    model=model,
                    limit=config["budget"],
                    emit=emit,
                )
        if action == "approve":
            return offline.implement(files)
        if planning:
            if task["repo"] != "demo" or not any(
                w in task["request"] for w in ("数量", "负数", "购物车", "quantity")
            ):
                raise ValueError("本地模式支持分析仓库和示例数量修复。自定义编码任务请先配置模型。")
            return offline.plan(task)
        return offline.answer(task, files)

    async def _sync(self, task, files, emit):
        remote = self.store.remote(task["repo"])
        if not remote:
            raise ValueError("本地快照没有远程地址，请重新导入文件夹")
        base = self.store.files(task["repo"])
        if files != base:
            raise ValueError("此任务有未导出的潜在变更，请新建任务后同步仓库")
        emit("step", "从远程仓库获取最新快照")
        name, branch, fresh = await asyncio.to_thread(clone, *remote)
        validate(fresh)
        if fresh == base:
            return "仓库已是最新版本。"
        task["repo"] = uuid4().hex
        self.store.add_repo(task["repo"], name, branch, fresh, remote[0])
        files.clear()
        files.update(fresh)
        return "已切换到最新快照，历史任务的仓库副本保留。"
