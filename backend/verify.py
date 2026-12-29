import asyncio
import shutil
import sys
import tempfile
from pathlib import Path
from uuid import uuid4

from .agent.offline import implement
from .workspace import DEMO


async def verify(files, demo=False):
    trusted = DEMO.copy()
    implement(trusted)
    builtin = demo and files == trusted
    if not builtin:
        if not any(Path(p).match("test*.py") for p in files):
            return "未运行", "暂仅支持 Python unittest，未检测到 test*.py"
        if not shutil.which("docker"):
            return "未运行", "未安装 Docker，已跳过外部代码测试"
    with tempfile.TemporaryDirectory() as root:
        work = Path(root) / "repo"
        work.mkdir()
        try:
            for name, content in files.items():
                target = work / name
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("x", encoding="utf-8") as f:
                    f.write(content)
        except OSError:
            return "未运行", "工作区存在路径冲突"
        name = "lite-" + uuid4().hex
        if builtin:
            # Only our exact, immutable example fixture is eligible for host execution.
            cmd = [sys.executable, "-I", "-B", "-m", "unittest", "discover", "-v"]
        else:
            cmd = [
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
                "--tmpfs=/tmp:size=16m",
                "--log-driver=none",
                "-v",
                f"{work}:/repo:ro",
                "-w",
                "/repo",
                "python:3.12-slim",
                "python",
                "-I",
                "-B",
                "-m",
                "unittest",
                "discover",
                "-v",
            ]
        proc = await asyncio.create_subprocess_exec(
            *cmd, cwd=work, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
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
            code, output = await asyncio.wait_for(collect(), timeout=30)
        except (asyncio.TimeoutError, asyncio.CancelledError) as exc:
            if proc.returncode is None:
                proc.kill()
            if not builtin:
                cleanup = await asyncio.create_subprocess_exec(
                    "docker",
                    "rm",
                    "-f",
                    name,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                await cleanup.wait()
            await proc.communicate()
            if isinstance(exc, asyncio.CancelledError):
                raise
            return "超时", "测试超过 30 秒"
        if code in (125, 126, 127) or "Ran 0 tests" in output:
            return "未运行", output
        if code != 0:
            return "测试失败", output
        return ("示例测试通过" if builtin else "测试通过"), output
