"""Collect compact, read-only evidence for project analysis without running repository code."""

import json
import re
from collections import Counter
from pathlib import PurePosixPath

MANIFESTS = {
    "pyproject.toml",
    "requirements.txt",
    "setup.py",
    "package.json",
    "go.mod",
    "cargo.toml",
    "pom.xml",
    "build.gradle",
    "composer.json",
    "gemfile",
    "mix.exs",
    "pubspec.yaml",
}
SOURCE = {
    ".py",
    ".js",
    ".mjs",
    ".jsx",
    ".ts",
    ".tsx",
    ".vue",
    ".java",
    ".go",
    ".rs",
    ".c",
    ".h",
    ".cpp",
    ".cs",
    ".rb",
    ".swift",
    ".kt",
    ".php",
    ".dart",
    ".ex",
    ".scala",
    ".sh",
}
SYMBOL = re.compile(
    r"^[ \t]*(?:(?:export|default|public|private|async|abstract|pub|static)\s+)*"
    r"(?:class|def|interface|function|func|fn|struct|enum|type|trait|const)\s+(\w+)",
    re.MULTILINE,
)


def clip(text, size):
    return text.encode("utf-8")[: max(0, size)].decode("utf-8", errors="ignore")


def manifest(path, text):
    if path.name.lower() == "package.json":
        try:
            data = json.loads(text)
            if isinstance(data, dict):
                return json.dumps(
                    {
                        k: data[k]
                        for k in ("name", "main", "bin", "engines", "dependencies", "devDependencies")
                        if k in data
                    },
                    ensure_ascii=False,
                )
        except (ValueError, RecursionError):
            pass
    if path.name.lower() == "pyproject.toml":
        # Omit unrelated tool sections to prioritize project dependencies and CLI entry points.
        keep = False
        lines = []
        for line in text.splitlines():
            if line.startswith("["):
                keep = line.strip() in (
                    "[project]",
                    "[project.scripts]",
                    "[build-system]",
                    "[tool.poetry.dependencies]",
                )
            if keep and line.strip() and not line.lstrip().startswith("#"):
                lines.append(line.split("#", 1)[0].strip())
        if lines:
            return "\n".join(lines)
    return text


def overview(files):
    def prefix(path, limit):
        if hasattr(files, "prefix"):
            return files.prefix(str(path), limit)
        return files[str(path)][:limit]

    paths = sorted(map(PurePosixPath, files), key=lambda p: (len(p.parts), str(p)))
    roots = Counter(p.parts[0] + "/" if len(p.parts) > 1 else p.name for p in paths)
    ext = Counter(p.suffix.lower() for p in paths if p.suffix)
    parts = [
        f"仓库共 {len(paths)} 个文本文件。以下为本地提取的索引和节选，可能不完整。",
        "文件类型：" + str(ext.most_common(12)),
        "根目录与文件数：" + clip(" ".join(f"{k}({v})" for k, v in roots.most_common()), 1100),
    ]
    metadata = []
    for p in paths:
        if p.name.lower() in MANIFESTS:
            metadata.append(f"{p}\n{clip(manifest(p, prefix(p, 64000)), 2000)}")
            if len(metadata) >= 4:
                break
    parts.append(clip("\n".join(metadata), 3000))
    readme = next((p for p in paths if p.stem.lower() == "readme"), None)
    if readme:
        parts.append(f"{readme}\n{clip(prefix(readme, 850), 850)}")
    parts.append("源码路径与主要声明（按文件节选）")
    # Prioritize production code over docs, tests and generated output.
    secondary = {"docs", "doc", "test", "tests", "examples", "vendor", "build", "dist", "fixtures"}
    sources = [p for p in paths if p.suffix.lower() in SOURCE]
    sources.sort(
        key=lambda p: (
            bool(secondary.intersection(p.parts)),
            p.stem not in ("main", "index", "app", "__main__"),
        )
    )
    left = 6100
    for p in sources:
        symbols = list(dict.fromkeys(SYMBOL.findall(prefix(p, 16000))))[:10]
        row = str(p) + ("  " + ", ".join(symbols)[:125] if symbols else "")
        left -= len(row.encode()) + 1
        if left < 0:
            break
        parts.append(row)
    return "\n".join(parts)
