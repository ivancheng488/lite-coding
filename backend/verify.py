"""Run fixed commands on an exported, read-only tree. Never execute project code on the host."""

import asyncio
import importlib.util
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from uuid import uuid4

from .git_workspace import checked_path
from .wasi_runtime import DIGEST

GUEST = Path(__file__).resolve().parents[1] / ".lite" / "wasi" / DIGEST
PYTHON = "python -m unittest discover -v"
NODE = "node --test"
NPM = "npm test"
COMMANDS = {
    PYTHON: ("python:3.12-slim", ["python", "-I", "-B", "-m", "unittest", "discover", "-v"]),
    NODE: ("node:22-slim", ["node", "--test"]),
    NPM: ("node:22-slim", ["npm", "--offline", "--ignore-scripts", "test"]),
}
TIMEOUT = 45
PASSED = "测试通过"
FAILED = "测试失败"
SKIPPED = "未运行"
TIMEOUT_STATUS = "超时"


def wasi_available():
    return (GUEST / "python.wasm").is_file() and importlib.util.find_spec("wasmtime") is not None


def suites(files):
    tests = []
    if any(Path(p).match("test*.py") for p in files):
        tests.append(PYTHON)
    try:
        package = json.loads(files.get("package.json", "{}"))
        script = package.get("scripts", {}).get("test")
    except (ValueError, AttributeError):
        script = None
    if script:
        tests.append(NPM)
    elif any(p.endswith((".test.js", ".test.mjs", ".test.cjs", ".spec.js")) for p in files):
        tests.append(NODE)
    return tests


def docker_args(work, name, command):
    image, argv = COMMANDS[command]
    return [
        "docker",
        "run",
        "--name",
        name,
        "--rm",
        "--pull=never",
        "--network=none",
        "--read-only",
        "--user=65534:65534",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--pids-limit=48",
        "--memory=256m",
        "--cpus=1",
        "--tmpfs=/tmp:size=32m,noexec,nosuid,nodev",
        "--log-driver=none",
        "-e",
        "HOME=/tmp",
        "--mount",
        f"type=bind,src={work},dst=/repo,readonly",
        "-w",
        "/repo",
        image,
        *argv,
    ]


def export(files, work):
    work.mkdir()
    for name in files:
        src = checked_path(files.root, name)
        dst = work / name
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
        dst.chmod(0o444)


async def execute(argv, container=None):
    # Never pass project credentials to the runner. WASI explicitly configures its guest environment.
    env = {k: os.environ[k] for k in ("PATH", "HOME", "TMPDIR", "LANG") if k in os.environ}
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        env=env,
    )

    async def collect():
        output = bytearray()
        while True:
            chunk = await proc.stdout.read(4096)
            if not chunk:
                break
            output.extend(chunk)
            del output[:-8000]
        return await proc.wait(), output.decode(errors="replace")

    try:
        code, output = await asyncio.wait_for(collect(), timeout=TIMEOUT)
    except (asyncio.TimeoutError, asyncio.CancelledError) as exc:
        if proc.returncode is None:
            proc.kill()
        if container:
            cleanup = await asyncio.create_subprocess_exec(
                "docker",
                "rm",
                "-f",
                container,
                env=env,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            try:
                await asyncio.wait_for(cleanup.wait(), 5)
            except asyncio.TimeoutError:
                cleanup.kill()
                await cleanup.wait()
        await proc.communicate()
        if isinstance(exc, asyncio.CancelledError):
            raise
        return TIMEOUT_STATUS, f"测试超过 {TIMEOUT} 秒"
    if (container and code in (125, 126, 127)) or code < 0:
        return SKIPPED, output or "隔离环境不可用"
    if "Ran 0 tests" in output or "# tests 0" in output or "ℹ tests 0" in output:
        return SKIPPED, output
    return (FAILED if code else PASSED), output


async def verify(files, command):
    if command not in COMMANDS:
        raise ValueError("不支持该命令")
    docker = shutil.which("docker")
    wasi = command == PYTHON and wasi_available()
    if not docker and not wasi:
        return SKIPPED, "没有可用的隔离运行时，请准备 Docker 镜像或 Python WASI"
    try:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "repo"
            copying = asyncio.create_task(asyncio.to_thread(export, files, work))
            try:
                await asyncio.shield(copying)
            except asyncio.CancelledError:
                await copying
                raise
            if docker:
                name = "lite-" + uuid4().hex
                status, log = await execute(docker_args(work, name, command), name)
                if not wasi or status != SKIPPED:
                    return status, "Docker · " + command + "\n" + log
            runner = Path(__file__).with_name("wasi_runner.py")
            status, log = await execute([sys.executable, "-I", str(runner), str(GUEST), str(work)])
            if "Ran " not in log and status != TIMEOUT_STATUS:
                status = SKIPPED
            return status, "WASI · " + command + "\n" + log
    except OSError:
        return SKIPPED, "准备隔离执行环境失败，请检查文件路径、磁盘和运行时"
