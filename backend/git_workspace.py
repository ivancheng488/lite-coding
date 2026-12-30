"""Managed repositories. The original local folder is never a Git working directory here."""

import os
import re
import shlex
import shutil
import subprocess
import tempfile
from collections.abc import Mapping
from pathlib import Path
from uuid import uuid4

from .workspace import allowed, validate, validate_remote


def clone_error(exc, github):
    if isinstance(exc, subprocess.TimeoutExpired):
        return "克隆超时，请检查网络或稍后重试"
    error = (exc.stderr or b"").lower()
    if b"remote branch" in error:
        return "找不到指定分支，请检查拼写或留空使用默认分支"
    if any(
        marker in error
        for marker in (
            b"could not read username",
            b"terminal prompts disabled",
            b"authentication failed",
            b"repository not found",
            b"error: 401",
            b"error: 403",
            b"error: 404",
        )
    ):
        if github:
            return "GitHub 仓库不存在或没有读取权限。请核对地址，私有仓库请在本机使用 gh auth login 登录有权限的账号。"
        return "请检查地址，Gitee 仅支持公开仓库"
    return "克隆失败，请检查网络、仓库地址和本地磁盘空间"


def git(cwd, *args, data=None, github=False):
    env = {
        "PATH": os.environ["PATH"],
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ALLOW_PROTOCOL": "https",
        "GIT_LITERAL_PATHSPECS": "1",
        "LC_ALL": "C",
    }
    options = []
    if github:
        # Git only invokes this helper on a GitHub authentication challenge.
        # Keep it out of .git/config and never put a token in the URL or arguments.
        local = Path(__file__).resolve().parents[1] / ".lite" / "bin"
        cli = shutil.which("gh") or shutil.which("gh", path=str(local))
        if cli:
            options = [
                "-c",
                f"credential.https://github.com.helper=!{shlex.quote(str(Path(cli).absolute()))} auth git-credential",
            ]
            config = Path(os.getenv("XDG_CONFIG_HOME") or Path.home() / ".config") / "gh"
            env.update(
                GH_CONFIG_DIR=os.getenv("GH_CONFIG_DIR") or str(config),
                XDG_STATE_HOME=os.getenv("XDG_STATE_HOME") or str(Path.home() / ".local/state"),
                GH_PROMPT_DISABLED="1",
                GH_NO_UPDATE_NOTIFIER="1",
            )
    try:
        return subprocess.run(
            [
                "git",
                "-c",
                "core.hooksPath=/dev/null",
                "-c",
                "core.quotepath=false",
                "-c",
                "user.name=Lite Coding",
                "-c",
                "user.email=local@lite.invalid",
                "-c",
                "http.followRedirects=false",
                *options,
                *args,
            ],
            cwd=cwd,
            env=env,
            input=data,
            capture_output=True,
            check=True,
            timeout=90,
        ).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        if args[0] == "clone" and isinstance(
            exc, (subprocess.CalledProcessError, subprocess.TimeoutExpired)
        ):
            raise ValueError(clone_error(exc, github)) from None
        raise ValueError(f"Git 操作失败（{args[0]}），请检查工作区、磁盘和 Git 环境") from exc


def child(root, key):
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", key) or (root / key).is_symlink():
        raise ValueError("工作区标识无效")
    return root / key


def checked_path(root, name):
    if not allowed(name):
        raise ValueError("文件路径无效")
    path = root
    for part in name.split("/"):
        path = path / part
        if path.is_symlink():
            raise ValueError("工作区不允许符号链接")
    if path.exists() and (not path.is_file() or path.stat().st_nlink != 1):
        raise ValueError("只支持普通文件")
    return path


def remote_entries(root):
    """Check UTF-8 and NULs in batches without retaining the repository in Python."""
    batch = []
    size = 0
    seen = set()
    for row in git(root, "ls-tree", "-rlz", "HEAD").split(b"\0"):
        if not row:
            continue
        info, raw = row.split(b"\t", 1)
        mode, _, oid, length = info.split()
        try:
            name = raw.decode()
        except UnicodeDecodeError:
            continue
        if mode not in (b"100644", b"100755") or not allowed(name):
            continue
        if name.casefold() in seen:
            raise ValueError("存在大小写冲突的路径")
        seen.add(name.casefold())
        batch.append((mode, oid, raw, int(length)))
        size += int(length)
        if size >= 4 * 1024 * 1024 or len(batch) >= 2048:
            yield from text_entries(root, batch)
            batch = []
            size = 0
    if batch:
        yield from text_entries(root, batch)


def text_entries(root, entries):
    data = b"".join(oid + b"\n" for _, oid, _, _ in entries)
    blobs = git(root, "cat-file", "--batch", data=data)
    offset = 0
    for mode, oid, raw, n in entries:
        start = blobs.index(b"\n", offset) + 1
        offset = start + n + 1
        if blobs.find(b"\0", start, start + n) != -1:
            continue
        try:
            str(memoryview(blobs)[start : start + n], "utf-8")
        except UnicodeDecodeError:
            continue
        yield mode + b" " + oid + b"\t" + raw + b"\0"


def configure(root):
    info = root / ".git/info"
    info.mkdir(exist_ok=True)
    (info / "attributes").write_text("* -text -filter -ident -working-tree-encoding diff\n")
    git(root, "config", "core.hooksPath", os.devnull)


class Files(Mapping):
    """Enumerate tracked paths once. Fetch file bodies only when a tool needs them."""

    def __init__(self, root, *, writable=False):
        self.root = root
        self.writable = writable
        self.revision = git(root, "rev-parse", "HEAD").decode().strip()
        self.paths = dict.fromkeys(git(root, "ls-files", "-z").decode().split("\0")[:-1])
        self.names = {p.casefold() for p in self.paths}
        self.version = 0
        self.modified = set()

    def __iter__(self):
        return iter(self.paths)

    def __len__(self):
        return len(self.paths)

    def __contains__(self, path):
        return path in self.paths

    def __getitem__(self, path):
        if path not in self.paths:
            raise KeyError(path)
        return checked_path(self.root, path).read_bytes().decode()

    def lines(self, name):
        if name not in self.paths:
            raise KeyError(name)
        with checked_path(self.root, name).open(encoding="utf-8") as fh:
            for line in fh:
                yield line.rstrip("\n")

    def prefix(self, name, limit):
        if name not in self.paths:
            raise KeyError(name)
        with checked_path(self.root, name).open(encoding="utf-8", newline="") as fh:
            return fh.read(limit)

    def __setitem__(self, name, text):
        if not self.writable or "\0" in text:
            raise ValueError("仅可修改已批准工作区的文本文件")
        path = checked_path(self.root, name)
        if name not in self.paths and (name.casefold() in self.names or path.exists()):
            raise ValueError("文件名冲突")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text.encode())
        except OSError as exc:
            raise ValueError("文件写入失败，请检查路径冲突") from exc
        self.names.add(name.casefold())
        self.paths[name] = None
        self.modified.add(name)
        self.version += 1

    def stage(self):
        if not self.modified:
            return False
        names = b"".join(name.encode() + b"\0" for name in self.modified)
        git(self.root, "add", "--force", "--pathspec-from-file=-", "--pathspec-file-nul", data=names)
        return git(self.root, "write-tree").strip() != git(self.root, "rev-parse", "HEAD^{tree}").strip()

    def pending_diff(self):
        if not self.stage():
            return "本轮尚无改动"
        return git(
            self.root, "diff", "--cached", "--no-ext-diff", "--no-textconv", "HEAD", "--"
        ).decode()

    def pending_status(self):
        self.stage()
        return git(self.root, "status", "--porcelain", "--untracked-files=no").decode() or "工作区干净"

    def checkpoint(self):
        git(self.root, "commit", "--quiet", "-m", "Save approved task changes")
        self.revision = git(self.root, "rev-parse", "HEAD").decode().strip()


class Workspaces:
    def __init__(self, root):
        self.repos = root.resolve() / "repos"
        self.trees = root.resolve() / "workspaces"
        for path in (self.repos, self.trees):
            path.mkdir(mode=0o700, parents=True, exist_ok=True)

    def import_files(self, key, files):
        validate(files)
        dest = child(self.repos, key)
        with tempfile.TemporaryDirectory(dir=self.repos) as tmp:
            path = Path(tmp) / "repo"
            path.mkdir()
            git(path, "init", "-q")
            configure(path)
            for name, content in files.items():
                target = checked_path(path, name)
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("xb") as fh:
                    fh.write(content.encode())
            git(path, "add", "-f", "--all", "--", ".")
            git(path, "commit", "--quiet", "-m", "Import repository baseline")
            path.rename(dest)

    def import_remote(self, key, url, branch, previous=None):
        validate_remote(url, branch)
        dest = child(self.repos, key)
        with tempfile.TemporaryDirectory(dir=self.repos) as tmp:
            root = Path(tmp) / "repo"
            git(
                tmp,
                "clone",
                "--quiet",
                "--depth=1",
                "--no-checkout",
                "--no-tags",
                *(["--branch", branch] if branch else []),
                "--",
                url,
                str(root),
                github=url.startswith("https://github.com/"),
            )
            branch = git(root, "rev-parse", "--abbrev-ref", "HEAD").decode().strip()
            configure(root)
            entries = b"".join(remote_entries(root))
            if not entries:
                raise ValueError("仓库需要至少包含一个文本文件")
            git(root, "read-tree", "--empty")
            git(root, "update-index", "-z", "--index-info", data=entries)
            tree = git(root, "write-tree").strip()
            if previous and tree == git(child(self.repos, previous), "rev-parse", "HEAD^{tree}").strip():
                return None
            # Keep origin and its source revision intact, detach our filtered baseline.
            git(root, "update-ref", "--no-deref", "HEAD", "HEAD")
            git(root, "checkout-index", "--all")
            if tree != git(root, "rev-parse", "HEAD^{tree}").strip():
                git(root, "commit", "-q", "-m", "Limit workspace to allowed UTF-8 files")
            root.rename(dest)
        return url.split("/")[-1].removesuffix(".git"), branch

    def baseline(self, key):
        return Files(child(self.repos, key))

    def view(self, task):
        if not task.get("workspace"):
            return self.baseline(task["repo"])
        return Files(child(self.trees, task["workspace"]))

    def checkout(self, task):
        repo = child(self.repos, task["repo"])
        work = child(self.trees, task["id"] + "-" + uuid4().hex)
        revision = task.get("revision", "HEAD")
        if revision != "HEAD" and not re.fullmatch(r"[a-f0-9]{40,64}", revision):
            raise ValueError("工作区版本无效")
        git(repo, "worktree", "add", "--detach", "-q", str(work), revision)
        return Files(work, writable=True)

    def retire(self, repo, previous):
        """After a new checkpoint, remove only the previous clean, unmodified checkout."""
        root = child(self.trees, previous["workspace"])
        if git(root, "rev-parse", "HEAD").decode().strip() != previous["revision"]:
            return
        if git(root, "status", "--porcelain", "--ignored"):
            return
        git(child(self.repos, repo), "worktree", "remove", str(root))

    def discard(self, repo, work):
        # Only an unpublished checkout created for this approval may be discarded.
        if work.root.parent != self.trees or work.root.is_symlink() or not work.writable:
            raise ValueError("无法丢弃已保存的工作区")
        git(child(self.repos, repo), "worktree", "remove", "--force", str(work.root))

    def diff(self, task):
        if not task.get("workspace"):
            return ""
        root = child(self.repos, task["repo"])
        return git(
            root, "diff", "--no-ext-diff", "--no-textconv", "--binary", "HEAD", task["revision"], "--"
        ).decode()
