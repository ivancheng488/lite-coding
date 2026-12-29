"""DeepSeek preset, key verification and local persistence."""

import httpx
from dotenv import set_key

DEEPSEEK_URL = "https://api.deepseek.com"
DEEPSEEK_MODEL = "deepseek-flash"


async def save_deepseek(path, key, transport):
    if not key or not all(c.isascii() and (c.isalnum() or c in "-_.") for c in key):
        raise ValueError("请填写有效的 DeepSeek API Key")
    try:
        async with httpx.AsyncClient(timeout=15, transport=transport, trust_env=False) as client:
            response = await client.get(
                DEEPSEEK_URL + "/models", headers={"Authorization": "Bearer " + key}
            )
            response.raise_for_status()
            available = {m["id"] for m in response.json()["data"]}
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code in (401, 403):
            raise ValueError("DeepSeek 拒绝了此密钥，请检查后重试") from None
        raise ValueError(f"DeepSeek 验证失败（HTTP {exc.response.status_code}），未保存") from None
    except (httpx.HTTPError, KeyError, TypeError, ValueError):
        raise ValueError("无法获取 DeepSeek 模型列表，请检查网络后重试") from None
    if DEEPSEEK_MODEL not in available:
        raise ValueError("当前账户的可用模型中没有 deepseek-flash，未保存")
    if path.is_symlink():
        raise ValueError("请使用普通 .env 文件保存配置")
    set_key(path, "LITE_BASE_URL", DEEPSEEK_URL)
    set_key(path, "LITE_MODEL", DEEPSEEK_MODEL)
    set_key(path, "DEEPSEEK_API_KEY", key)
    path.chmod(0o600)
