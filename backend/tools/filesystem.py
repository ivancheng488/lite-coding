from ..workspace import allowed, validate


def read(files, path, line):
    start = max(0, line - 1)
    return "\n".join(files[path].splitlines()[start : start + 100])


def _write(files, path, value):
    validate({**files, path: value})
    files[path] = value
    return "ok"


def edit(files, path, before, after):
    if not allowed(path):
        raise ValueError("无写权限")
    if not before or files[path].count(before) != 1:
        raise ValueError("需提供唯一匹配片段，请重新读取文件")
    return _write(files, path, files[path].replace(before, after, 1))


def create(files, path, content):
    if not allowed(path):
        raise ValueError("无写权限")
    if path in files:
        raise ValueError("工具不可用或文件已存在")
    return _write(files, path, content)
