import os

from dotenv import dotenv_values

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
    return {"model": model, "key": key, "url": url, "budget": int(env.get("LITE_TOKEN_BUDGET") or 60000)}
