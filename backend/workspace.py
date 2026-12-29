import difflib
import os
import re
import subprocess
import tempfile

DEMO = {
    "README.md": "# tiny-cart\n\n一个零依赖的 Python 购物车。价格以分为单位。\n\n运行测试：python -m unittest discover\n",
    "cart.py": '''"""Shopping cart amounts in cents."""


def subtotal(price, quantity):
    """Calculate the amount of one line item."""
    return price * quantity


def total(items):
    """Sum (price, quantity) pairs."""
    return sum(subtotal(price, quantity) for price, quantity in items)
''',
    "test_cart.py": """import unittest

from cart import subtotal, total


class CartTest(unittest.TestCase):
    def test_total(self):
        self.assertEqual(total([(200, 2), (100, 1)]), 500)
""",
}


def patch(base, files):
    result = []
    for path, content in sorted(files.items()):
        if base.get(path) == content:
            continue
        result.append(f"diff --git a/{path} b/{path}\n")
        if path not in base:
            result.append("new file mode 100644\n")
        lines = difflib.unified_diff(
            base.get(path, "").splitlines(True),
            content.splitlines(True),
            fromfile="a/" + path if path in base else "/dev/null",
            tofile="b/" + path,
        )
        for line in lines:
            result.append(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n")
    return "".join(result)


MAX_FILES = 1500
MAX_BYTES = 8_000_000
MAX_FILE = 300_000


def allowed(path):
    if not 0 < len(path) < 240 or re.search(r"[\\:\x00-\x1f\x7f]", path):
        return False
    for part in path.lower().split("/"):
        if part in (
            "",
            ".",
            "..",
            ".git",
            ".ssh",
            "node_modules",
            ".venv",
            "__pycache__",
            ".lite",
            ".aws",
            ".npmrc",
            ".netrc",
            "id_rsa",
            "id_ed25519",
            ".pypirc",
        ):
            return False
        if part.startswith(".env") or part.endswith((".pem", ".key", ".p12")):
            return False
    return True


def validate(files):
    if not 0 < len(files) <= MAX_FILES:
        raise ValueError("仓库需要包含 1 到 1500 个文本文件")
    size = 0
    seen = set()
    for path, data in files.items():
        length = len(data.encode())
        if not allowed(path) or path.casefold() in seen or length > MAX_FILE or "\0" in data:
            raise ValueError("无法导入该路径或内容：" + path[:240])
        size += length
        seen.add(path.casefold())
    if size > MAX_BYTES:
        raise ValueError("文本文件总大小超过 8 MB，请选择更小的目录")


def clone(url, branch):
    if not re.fullmatch(r"https://(github\.com|gitee\.com)/[\w.-]+/[\w.-]+", url):
        raise ValueError("请输入 GitHub 或 Gitee 的公开 HTTPS 仓库地址")
    if branch and not re.fullmatch(r"[\w][\w./-]{0,150}", branch):
        raise ValueError("分支名无效")
    with tempfile.TemporaryDirectory() as tmp:

        def git(*args, data=None):
            return subprocess.run(
                ["git", "-c", "http.followRedirects=false", *args],
                env={
                    "PATH": os.environ["PATH"],
                    "HOME": tmp,
                    "GIT_CONFIG_NOSYSTEM": "1",
                    "GIT_TERMINAL_PROMPT": "0",
                    "GIT_ALLOW_PROTOCOL": "https",
                },
                cwd=tmp,
                timeout=45,
                check=True,
                capture_output=True,
                input=data,
            ).stdout

        git(
            "clone",
            "--quiet",
            "--depth=1",
            "--no-checkout",
            "--no-tags",
            *(["--branch", branch] if branch else []),
            "--",
            url,
            ".",
        )
        branch = git("rev-parse", "--abbrev-ref", "HEAD").decode().strip()
        entries = []
        for row in git("ls-tree", "-rlz", "HEAD").split(b"\0"):
            if not row:
                continue
            info, raw = row.split(b"\t", 1)
            mode, _, sha, n = info.split()
            path = raw.decode(errors="replace")
            if mode in (b"100644", b"100755") and int(n) <= MAX_FILE and allowed(path):
                entries.append((path, sha, int(n)))
        if len(entries) > MAX_FILES or sum(x[2] for x in entries) > MAX_BYTES:
            raise ValueError("仓库过大，请改用本地文件夹导入子目录")
        blobs = git("cat-file", "--batch", data=b"".join(sha + b"\n" for _, sha, _ in entries))
        files = {}
        offset = 0
        for path, _, n in entries:
            start = blobs.index(b"\n", offset) + 1
            offset = start + n + 1
            try:
                text = blobs[start : start + n].decode()
                if "\0" not in text:
                    files[path] = text
            except UnicodeDecodeError:
                continue
        return url.split("/")[-1].removesuffix(".git"), branch, files
