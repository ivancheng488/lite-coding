import difflib


def report_finding(files, base, emit, path, line, severity, title, description):
    lines = files.get(path, "").splitlines()
    if type(line) is not int or not 1 <= line <= len(lines) or severity not in ("high", "medium", "low"):
        raise ValueError("文件、行号或严重等级无效")
    if getattr(base, "revision", base) != getattr(files, "revision", files):
        matcher = difflib.SequenceMatcher(None, base.get(path, "").splitlines(), lines)
        if not any(
            tag in ("insert", "replace") and start < line <= end
            for tag, _, _, start, end in matcher.get_opcodes()
        ):
            raise ValueError("审查位置不在新增或修改行中")
    finding = {
        "path": path,
        "line": line,
        "severity": severity,
        "title": title,
        "description": description,
    }
    emit("finding", f"**{severity} · {path}:{line}** — {title}\n\n{description}", finding=finding)
    return "已记录"
