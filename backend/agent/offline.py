from collections import Counter
from pathlib import Path


def plan(task):
    return (
        "### 修复购物车数量校验\n\n本地示例按以下固定步骤执行。补充意见仅作记录。\n\n"
        "1. 在 `cart.py` 的 `subtotal` 中拒绝零和负数，抛出 `ValueError`。\n"
        "2. 在 `test_cart.py` 中添加两个边界用例。\n"
        "3. 检查变更并尝试运行单元测试。\n\n" + "**需求记录**\n\n" + task["request"]
    )


def implement(files):
    if "if quantity <= 0:" in files["cart.py"]:
        return "数量校验已存在。"
    files["cart.py"] = files["cart.py"].replace(
        "    return price * quantity",
        '    if quantity <= 0:\n        raise ValueError("quantity must be positive")\n    return price * quantity',
    )
    files["test_cart.py"] += """
    def test_invalid_quantities(self):
        for quantity in (0, -1):
            with self.subTest(quantity=quantity), self.assertRaises(ValueError):
                subtotal(100, quantity)
"""
    return "已添加数量校验，补充了零和负数的测试用例。"


def answer(task, files):
    paths = sorted(files)
    kind = task["intent"]
    if kind == "review" and task["repo"] == "demo":
        if "if quantity <= 0:" not in files["cart.py"]:
            return (
                "### 发现 1 个问题\n\n**中等 · `cart.py:6`**\n\n"
                "`subtotal(100, -1)` 返回 -100，导致总额减少。建议拒绝非正数量，并补充边界测试。"
            )
        return "示例检查通过。已找到数量校验。这项检查只覆盖购物车数量。"
    counts = Counter(Path(p).suffix or "无后缀" for p in paths)
    summary = " · ".join(f"{name} × {count}" for name, count in counts.most_common(8))
    report = f"### 仓库概览\n共 {len(files)} 个文本文件，{summary}。\n\n"
    if task["repo"] == "demo":
        report += (
            "这是一个零依赖的 Python 购物车。\n\n"
            "- `cart.py` 用 `subtotal` 计算单项金额，`total` 汇总全部商品。\n"
            "- `test_cart.py` 使用 unittest 验证购物车总额。\n"
            "- `README.md` 记录金额单位和测试命令。\n\n"
        )
    if kind in ("review", "qa"):
        report += "本地模式仅提供结构概览和示例检查。针对具体问题的分析需要配置模型。\n\n"
    return report + "~~~text\n" + "\n".join(paths[:100]) + ("\n…" if len(paths) > 100 else "") + "\n~~~"
