from collections import Counter
from pathlib import Path


def answer(task, files):
    paths = sorted(files)
    kind = task["intent"]
    counts = Counter(Path(p).suffix or "无后缀" for p in paths)
    summary = " · ".join(f"{name} × {count}" for name, count in counts.most_common(8))
    report = f"### 仓库概览\n共 {len(files)} 个文本文件，{summary}。\n\n"
    if kind in ("review", "qa"):
        report += "本地模式仅提供仓库概览。代码审查和问答请使用模型模式。\n\n"
    return report + "~~~text\n" + "\n".join(paths[:100]) + ("\n…" if len(paths) > 100 else "") + "\n~~~"
