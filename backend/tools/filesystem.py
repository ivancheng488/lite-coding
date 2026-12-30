from itertools import islice

from ..workspace import allowed


def read(files, path, line, limit=100):
    """Return a contiguous source range with a usable cursor instead of dropping its middle."""
    if type(line) is not int or line < 1 or type(limit) is not int or limit < 1:
        raise ValueError("line 和 limit 必须是正整数")
    limit = min(limit, 100)
    lines = files.lines(path) if hasattr(files, "lines") else files[path].splitlines()
    selected = []
    remaining = 5800  # Leave space for a continuation notice within the tool output cap.
    for row in islice(lines, line - 1, line + limit):
        if len(selected) == limit or len(row) > remaining:
            if not selected:
                return row[:remaining] + f"\n[第 {line} 行过长，仅显示开头。下一行 line={line + 1}]"
            next_line = line + len(selected)
            return (
                "\n".join(selected) + f"\n[已读第 {line}–{next_line - 1} 行，继续请用 line={next_line}]"
            )
        selected.append(row)
        remaining -= len(row) + 1
    if not selected:
        raise ValueError("起始行超出文件范围或文件为空")
    return "\n".join(selected)


def _write(files, path, value):
    if "\0" in value:
        raise ValueError("仅支持文本文件")
    files[path] = value
    return "ok"


def edit(files, path, before, after):
    if not allowed(path):
        raise ValueError("无写权限")
    current = files[path]
    if before == after:
        raise ValueError("替换内容与原文相同，文件未改变")
    if not before or current.count(before) != 1:
        raise ValueError("需提供唯一匹配片段，请重新读取文件")
    return _write(files, path, current.replace(before, after, 1))


def create(files, path, content):
    if not allowed(path):
        raise ValueError("无写权限")
    if path in files:
        raise ValueError("工具不可用或文件已存在")
    return _write(files, path, content)
