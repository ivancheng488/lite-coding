"""Schedule task stages and commit workspace snapshots only on success."""

import asyncio
import hashlib
import time
from contextlib import suppress
from functools import partial
from uuid import uuid4

from ..verify import PASSED, SKIPPED
from . import offline
from .intent import classify
from .loop import ExecutionPaused, generate


class TaskError(Exception):
    def __init__(self, status_code, detail):
        super().__init__(detail)
        self.status_code = status_code


def can_resume(task, events):
    if (
        task.get("engine") != "model"
        or task.get("intent") not in ("code", "plan")
        or not task.get("plan")
        or not task.get("version")
    ):
        return False
    if task["status"] == "paused":
        return True
    # Old releases discarded the checkout at the round or batch limit. Only recover a matching approval,
    # never a failed planning stage or a subsequent user request.
    if task["status"] != "failed" or not events:
        return False
    if events[-1]["kind"] != "error" or events[-1]["text"] not in {
        "超过 12 轮工具调用，已停止",
        "单轮工具调用次数超限",
    }:
        return False
    recent = (e for e in reversed(events) if e["kind"] in ("user", "plan"))
    approval = next(recent, {})
    while approval.get("kind") == "user" and approval.get("text") == f"继续执行方案 V{task['version']}":
        approval = next(recent, {})
    plan = next(recent, {})
    return (
        approval.get("kind") == "user"
        and approval.get("text") == f"批准方案 V{task['version']}"
        and plan.get("kind") == "plan"
        and plan.get("version") == task["version"]
        and plan.get("text") == task["plan"]
    )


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
        if not text.strip():
            raise TaskError(400, "请填写需求")
        if repo and not self.store.has_repo(repo):
            raise TaskError(400, "找不到所选仓库")
        if not repo and (intent != "auto" or engine != "model"):
            raise TaskError(400, "请先选择仓库")
        if engine == "local" and intent == "auto":
            raise TaskError(400, "自动识别需要模型。请启用模型或选择本地操作。")
        task = {
            "id": uuid4().hex,
            "title": text[:60],
            "repo": repo,
            "version": 0,
            "plan": "",
            "request": text,
            "intent": intent,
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
        if action == "resume":
            if version != task["version"] or not can_resume(task, self.store.events(key)):
                raise TaskError(409, "当前任务或方案版本无法继续，请刷新任务")
            return self._launch(task, "approve", f"继续执行方案 V{version}")
        if action == "follow":
            if task["status"] in ("waiting", "running") or not text.strip():
                raise TaskError(409, "请先完成当前步骤")
            if task["engine"] != "model":
                raise TaskError(400, "自然语言追问需要模型，请新建模型任务")
            return self._launch(task, "follow", text)
        if task["status"] != "waiting" or version != task["version"]:
            raise TaskError(409, "方案已更新或已执行，请刷新后重试")
        if action == "revise" and not text.strip():
            raise TaskError(400, "请填写修改意见")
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
        self.jobs[task["id"]] = asyncio.create_task(self._run(task, action, text, settings.copy()))
        return {"id": task["id"]}

    async def _route(self, task, action, text, config, emit):
        if action == "approve" or (action == "start" and task["intent"] != "auto"):
            return None
        async with self.model_factory(config) as model:
            decision = await classify(model, task, text, action, config, emit)

        if action == "revise":
            if decision.intent == "chat":
                return decision.answer
            if decision.intent not in ("plan", "code"):
                return "当前方案仍在等待审批。如需处理另一项仓库任务，请新建任务。"
            task["request"] += "\n补充要求：" + text
            return None

        task.pop("partial_version", None)
        task.update(intent=decision.intent, request=text, plan="")
        if decision.intent == "chat":
            return decision.answer
        if not task["repo"]:
            return "这个需求需要访问仓库。请先选择或导入仓库，再发送已保留的需求。"
        return None

    async def _run(self, task, action, text, config):
        store = self.store
        emit = partial(store.event, task)
        work = None
        previous = task.copy()
        saved = False
        try:
            answer = await self._route(task, action, text, config, emit)
            if answer is not None:
                emit("answer", answer, conversation=True)
                task["status"] = "waiting" if action == "revise" else "done"
                store.save(task)
                return
            if action == "approve":
                checkout = asyncio.create_task(asyncio.to_thread(store.workspaces.checkout, task))
                try:
                    work = await asyncio.shield(checkout)
                except asyncio.CancelledError:
                    work = await checkout
                    raise
                files = work
            else:
                files = await asyncio.to_thread(store.snapshot, task)
            planning = action != "approve" and task["intent"] in ("code", "plan")
            emit("step", "读取工作区 · " + str(len(files)) + " 个文件")
            paused = False
            try:
                message = await self._execute(task, files, action, config, emit)
            except ExecutionPaused as exc:
                paused = True
                message = str(exc)

            if planning:
                task["plan"] = message
                task["version"] += 1
                emit("plan", message, version=task["version"])
                task["status"] = "waiting"
            else:
                if work is not None:
                    if work.stage():
                        work.checkpoint()
                        task.update(workspace=work.root.name, revision=work.revision)
                        if paused:
                            task["partial_version"] = task["version"]
                            task["verification"] = SKIPPED
                            message += " 已保存本段改动，尚未完成验证。"
                    elif paused:
                        message += " 本段没有新增改动。"
                    elif previous.get("partial_version") != task["version"] or work.version:
                        raise ValueError("没有产生新的代码变更，请检查方案和工具记录。")
                if paused:
                    emit("step", message)
                    task["status"] = "paused"
                else:
                    task.pop("partial_version", None)
                    emit("answer", message)
                    task["status"] = "done"
                    if work is not None and task["verification"] != PASSED:
                        task["status"] = "unverified" if task["verification"] == SKIPPED else "needs_fix"
            store.save(task)
            saved = work is not None and task.get("workspace") == work.root.name
            if saved:
                work.writable = False
        except asyncio.CancelledError:
            task = {**previous, "tokens": task["tokens"]}
            task["status"] = "waiting" if action == "revise" else "cancelled"
            emit("step", "任务已取消，未保存本轮改动")
            store.save(task)
        except Exception as exc:  # noqa: BLE001 - persist a terminal state for every background job
            emit(
                "error",
                str(exc) if type(exc) is ValueError else "执行失败，请检查模型连接、响应格式与工作区",
            )
            task = {**previous, "tokens": task["tokens"]}
            task["status"] = "waiting" if action == "revise" else "failed"
            store.save(task)
        finally:
            self.jobs.pop(task["id"], None)
            if work is not None and not saved:
                await asyncio.to_thread(store.workspaces.discard, task["repo"], work)
            elif work is not None and previous.get("workspace"):
                with suppress(ValueError):
                    await asyncio.to_thread(store.workspaces.retire, task["repo"], previous)

    async def _execute(self, task, files, action, config, emit):
        if task["intent"] == "sync":
            return await self._sync(task, emit)
        if task["engine"] == "model" and task["intent"] != "inspect":
            async with self.model_factory(config) as model:
                return await generate(
                    task,
                    files,
                    action,
                    self.store.events(task["id"]),
                    await asyncio.to_thread(self.store.files, task["repo"]),
                    diff=await asyncio.to_thread(self.store.workspaces.diff, task),
                    model=model,
                    emit=emit,
                )
        if task["intent"] in ("code", "plan"):
            raise ValueError("本地模式支持查看仓库概览。制定方案和修改代码请使用模型模式。")
        return offline.answer(task, files)

    async def _sync(self, task, emit):
        remote = self.store.remote(task["repo"])
        if not remote:
            raise ValueError("本地快照没有远程地址，请重新导入文件夹")
        if task.get("workspace"):
            raise ValueError("此任务有未导出的潜在变更，请新建任务后同步仓库")
        emit("step", "从远程仓库获取最新快照")
        key = uuid4().hex
        if not await asyncio.to_thread(self.store.add_remote, key, *remote, task["repo"]):
            return "仓库已是最新版本。"
        task["repo"] = key
        return "已切换到最新快照，历史任务的仓库副本保留。"
