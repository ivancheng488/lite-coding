import asyncio
import json

from backend.agent.budget import FRAMING
from backend.agent.compaction import size
from backend.agent.loop import generate
from backend.models.base import Reply


def test_loop_pairs_tool_outputs_with_calls_without_http():
    class Model:
        name = "scripted"

        async def complete(self, *, messages, tools, max_tokens):
            if len(messages) == 2:
                assert {t["function"]["name"] for t in tools} == {"list_files", "search", "read"}
                calls = [
                    {
                        "id": "a",
                        "function": {"name": "list_files", "arguments": '{"prefix":"src/","offset":0}'},
                    },
                    {
                        "id": "b",
                        "function": {"name": "search", "arguments": json.dumps({"text": "hello"})},
                    },
                ]
                return Reply({"role": "assistant", "tool_calls": calls}, {"total_tokens": 15})
            assert messages[-2:] == [
                {"role": "tool", "tool_call_id": "a", "content": "src/main.py"},
                {"role": "tool", "tool_call_id": "b", "content": "src/main.py:1: print('hello')"},
            ]
            assert max_tokens == 5000 - 15 - FRAMING - size(tools) - size(messages)
            return Reply({"content": "src/main.py"}, {"total_tokens": 10})

    files = {"src/main.py": "print('hello')", "README.md": "Usage"}
    task = {"intent": "qa", "request": "哪里打印了 hello？", "tokens": 0}
    answer = asyncio.run(
        generate(
            task,
            files,
            "start",
            [],
            files.copy(),
            model=Model(),
            limit=5000,
            emit=lambda *args, **kwargs: None,
        )
    )
    assert answer == "src/main.py"
    assert task["tokens"] == 25
