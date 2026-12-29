"""Replay persisted task events in server-sent event format."""

import asyncio
import json


async def stream_events(store, key, cursor):
    while True:
        active = store.get(key)["status"] == "running"
        for event in store.events(key, cursor):
            cursor = event["id"]
            yield f"id: {cursor}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"
        if not active:
            yield "event: end\ndata: {}\n\n"
            return
        await asyncio.sleep(0.1)
