"""Shared HTTP boundary. Neither tokens nor response bodies go into run logs."""

import os
import re

import httpx

ARK = "https://ark.cn-beijing.volces.com/api/v3"


class PackError(Exception):
    """An actionable pipeline error safe to include in the run log."""


def required(name):
    value = os.environ.get(name, "").strip()
    if not value:
        raise PackError(f"缺少环境变量 {name}")
    return value


def post(client, service, url, token, body):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        response = client.post(url, headers=headers, json=body, follow_redirects=False)
    except httpx.TimeoutException:
        raise PackError(f"{service} 请求超时") from None
    except (httpx.HTTPError, httpx.InvalidURL, ValueError):
        raise PackError(f"{service} 连接失败，请检查地址、网络许可和代理") from None

    if response.is_success:
        return response
    code = response.status_code
    reason = {
        400: "参数或模型能力不匹配",
        401: "鉴权失败，请检查密钥",
        402: "余额或配额不足",
        403: "访问被拒绝，请检查权限和网络策略",
        404: "模型或接口不可用",
        429: "请求限流或配额不足",
        504: "请求超时",
    }.get(code, "接口不可用")
    if service == "volc" and code in (401, 403, 404):
        reason += "，请确认 VOLCENGINE_API_KEY 已开通指定方舟生图模型的调用权限"
    if service == "hf" and code in (401, 403):
        reason += "，请确认 HF_TOKEN_FOR_CODEX 具有 Inference Providers 权限"
    # Ark error codes help distinguish an inactive model from a malformed prompt.
    try:
        detail = response.json()["error"]["code"]
        if isinstance(detail, str) and re.fullmatch(r"[A-Za-z0-9._-]{1,100}", detail):
            reason += f" ({detail})"
    except (ValueError, KeyError, TypeError):
        pass
    raise PackError(f"{service} HTTP {code}，{reason}")
