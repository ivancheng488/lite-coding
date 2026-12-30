import re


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
    if not files:
        raise ValueError("仓库需要至少包含一个文本文件")
    seen = set()
    for path, data in files.items():
        if not allowed(path) or path.casefold() in seen or "\0" in data:
            raise ValueError("无法导入该路径或内容：" + path[:240])
        seen.add(path.casefold())


def validate_remote(url, branch):
    if not re.fullmatch(r"https://(github\.com|gitee\.com)/[\w.-]+/[\w.-]+", url):
        raise ValueError("请输入 GitHub 或 Gitee 的 HTTPS 仓库地址，不要在地址中填写密钥")
    if any(part in (".", "..") for part in url.split("/")[-2:]):
        raise ValueError("仓库路径无效")
    if branch and not re.fullmatch(r"[\w][\w./-]{0,150}", branch):
        raise ValueError("分支名无效")
