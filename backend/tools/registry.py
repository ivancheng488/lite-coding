"""Expose only the tools enabled for this task and approval stage."""

from functools import partial

from ..verify import COMMANDS
from .filesystem import create, edit, read
from .review import report_finding
from .search import list_files, search


def schema(name, description, /, *, optional=(), **params):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": {key: {"type": kind} for key, kind in params.items()},
                "required": [key for key in params if key not in optional],
                "additionalProperties": False,
            },
        },
    }


class ToolRegistry:
    def __init__(self, files, base, emit, *, intent, approved, checks=None):
        self.schemas = []
        self._handlers = {}
        self._register(
            "list_files",
            partial(list_files, files),
            "List up to 100 paths by prefix, offset starts at 0",
            prefix="string",
            offset="integer",
        )
        self._register(
            "read",
            partial(read, files),
            "Read a range from 1-based line. Optional positive limit (default and maximum 100 lines). Use the returned next line to continue.",
            path="string",
            line="integer",
            limit="integer",
            optional=("limit",),
        )
        self._register(
            "search", partial(search, files), "Find literal text, at most 40 matches", text="string"
        )
        if intent == "review":
            self._register(
                "report_finding",
                partial(report_finding, files, base, emit),
                "Report one verified issue. line is 1-based; severity=high/medium/low",
                path="string",
                line="integer",
                severity="string",
                title="string",
                description="string",
            )
        elif approved and intent in ("code", "plan"):
            self._register(
                "edit",
                partial(edit, files),
                "Replace one unique exact snippet, preserving indentation",
                path="string",
                before="string",
                after="string",
            )
            self._register(
                "create",
                partial(create, files),
                "Create a new UTF-8 file",
                path="string",
                content="string",
            )

            if checks is not None:
                self._register("git_status", files.pending_status, "List changes from this approval")
                self._register("git_diff", files.pending_diff, "Inspect the diff from this approval")
                self._register(
                    "run_tests", checks.run_tests, "Run detected tests in an isolated environment"
                )
                self._register(
                    "run_command",
                    checks.run_command,
                    "Run exactly one sandboxed command from: " + ", ".join(COMMANDS),
                    command="string",
                )

    def _register(self, name, handler, description, /, **params):
        self.schemas.append(schema(name, description, **params))
        self._handlers[name] = handler

    def resolve(self, name):
        if name not in self._handlers:
            raise ValueError("已拦截越权工具调用：" + name)
        return self._handlers[name]
