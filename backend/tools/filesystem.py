from itertools import islice

from ..workspace import allowed


def read(files, path, line):
    start = max(0, line - 1)
    lines = files.lines(path) if hasattr(files, "lines") else files[path].splitlines()
    return "\n".join(islice(lines, start, start + 100))


def _write(files, path, value):
    if "\0" in value:
        raise ValueError("仅支持文本文件")
    files[path] = value
    return "ok"


def edit(files, path, before, after):
    if not allowed(path):
        raise ValueError("无写权限")
    current = files[path]
    if not before or current.count(before) != 1:
        raise ValueError("需提供唯一匹配片段，请重新读取文件")
    return _write(files, path, current.replace(before, after, 1))


def create(files, path, content):
    if not allowed(path):
        raise ValueError("无写权限")
    if path in files:
        raise ValueError("工具不可用或文件已存在")
    return _write(files, path, content)
