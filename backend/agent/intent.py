import re


def classify(text):
    if re.fullmatch(
        r"(?:你好[，, ]*)?(?:你是谁|你是什么模型|你能做什么|介绍一下你自己)[?？。！!]*", text.strip()
    ):
        return "identity"
    for kind, terms in [
        ("sync", r"^(同步仓库|同步代码|sync)$"),
        ("inspect", r"^(查看文件|文件列表|查看工作区|inspect)$"),
        ("review", r"审查|评审|review"),
        ("plan", r"制定方案|规划|^plan\b"),
        ("code", r"修复|改|实现|新增|添加|增加|补充|重构|优化|fix|add|create|编写"),
        ("analysis", r"分析|结构|架构|技术栈|概览|介绍|analy"),
        ("qa", r"[?？]|解释|什么|如何|怎么|哪里|why|how"),
    ]:
        if re.search(terms, text, re.IGNORECASE):
            return kind
    return "code"
