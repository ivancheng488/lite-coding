import os

from dotenv import dotenv_values

from ..agent.compaction import DEFAULT_CONTEXT_BYTES
from .deepseek import DEEPSEEK_MODEL, DEEPSEEK_URL


def config(path):
    # Never export project secrets into the environment inherited by child processes.
    env = {**dotenv_values(path, interpolate=False), **os.environ}
    url = (env.get("LITE_BASE_URL") or DEEPSEEK_URL).rstrip("/")
    model = env.get("LITE_MODEL") or ""
    key = env.get("LITE_API_KEY") or ""
    if url == DEEPSEEK_URL:
        key = env.get("DEEPSEEK_API_KEY") or key
        model = (model or DEEPSEEK_MODEL) if key else ""
    window = int(env.get("LITE_CONTEXT_BYTES") or DEFAULT_CONTEXT_BYTES)
    if window <= 0:
        raise ValueError("LITE_CONTEXT_BYTES 必须为正整数")
    return {
        "context_bytes": window,
        "model": model,
        "key": key,
        "url": url,
        "budget": int(env.get("LITE_TOKEN_BUDGET") or 60000),
    }
