"""Configured text embeddings for both ingestion and search. No provider fallback."""

import hashlib
import math
import os
from array import array
from dataclasses import dataclass
from typing import Protocol

import httpx

from .errors import LibraryError


# pgvector's HNSW index accepts up to 4000 dimensions with a halfvec expression.
MAX_DIMENSIONS = 4000


class EmbeddingProvider(Protocol):
    @property
    def dimensions(self) -> int: ...

    @property
    def model_id(self) -> str: ...

    def embed(self, texts: list[str]) -> list[list[float]]: ...


def dimensions() -> int:
    """Read the pgvector HNSW dimension without needing inference credentials."""
    value = os.getenv("EMBEDDING_DIMENSIONS", "1536").strip()
    if not (value.isascii() and value.isdecimal() and len(value) <= 4 and 1 <= int(value) <= MAX_DIMENSIONS):
        raise LibraryError("EMBEDDING_DIMENSIONS 必须是 1 到 4000 之间的整数")
    return int(value)


def validate_vectors(vectors, count: int, dimensions: int) -> list[list[float]]:
    if type(dimensions) is not int or not 1 <= dimensions <= MAX_DIMENSIONS:
        raise LibraryError("无效的 Embedding 维度")
    if not isinstance(vectors, list) or len(vectors) != count:
        raise LibraryError("Embedding 返回的向量数量与输入数量不符")
    result = []
    for row in vectors:
        if not isinstance(row, list) or len(row) != dimensions:
            raise LibraryError(f"Embedding 返回的向量维度不符，预期 {dimensions} 维，请检查 EMBEDDING_DIMENSIONS")
        if any(type(value) not in (float, int) for value in row):
            raise LibraryError("Embedding 向量包含非数值元素")
        # pgvector stores float32. Overflow or underflow can invalidate a Python float.
        try:
            stored = array("f", row)
        except OverflowError:
            raise LibraryError("Embedding 向量数值超出范围") from None
        if not all(map(math.isfinite, stored)) or not any(stored):
            raise LibraryError("Embedding 向量包含非有限值或为全零，无法计算余弦距离")
        result.append(list(map(float, row)))
    return result


def _required(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise LibraryError(f"缺少环境变量 {name}")
    return value


def _endpoint(url: str) -> httpx.URL:
    try:
        parsed = httpx.URL(url.rstrip("/"))
        host = parsed.host
    except (httpx.InvalidURL, ValueError):
        raise LibraryError("Embedding 接口地址无效") from None
    if not host or parsed.userinfo or parsed.query or parsed.fragment:
        raise LibraryError("Embedding 接口地址无效，请勿附加凭证、查询参数或片段")
    local = parsed.scheme == "http" and host in ("localhost", "127.0.0.1", "::1")
    if parsed.scheme != "https" and not local:
        raise LibraryError("Embedding 接口需要 HTTPS，回环地址允许本地 HTTP")
    return parsed


def get_provider(*, transport: httpx.BaseTransport | None = None) -> EmbeddingProvider:
    """Resolve one configured model without opening a connection."""
    service = os.getenv("EMBEDDING_PROVIDER", "").strip().lower()
    if not service:
        configured = [name for name, key in (("volc", "VOLCENGINE"), ("openai", "OPENAI"))
                      if os.getenv(f"{key}_EMBEDDING_MODEL", "").strip()]
        if len(configured) != 1:
            raise LibraryError("请指定 EMBEDDING_PROVIDER 并配置 VOLCENGINE_EMBEDDING_MODEL 或 OPENAI_EMBEDDING_MODEL")
        service = configured[0]
    if service == "volc":
        model = _required("VOLCENGINE_EMBEDDING_MODEL")
        key = _required("VOLCENGINE_API_KEY")
        default = "https://ark.cn-beijing.volces.com/api/v3/embeddings"
        if model.startswith("doubao-embedding-vision"):
            default += "/multimodal"
        url = _endpoint(os.getenv("VOLCENGINE_EMBEDDING_URL", default).strip())
    elif service == "openai":
        model = _required("OPENAI_EMBEDDING_MODEL")
        key = _required("OPENAI_API_KEY")
        base = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").strip().rstrip("/")
        url = _endpoint(base + "/embeddings")
    else:
        raise LibraryError("EMBEDDING_PROVIDER 必须为 volc 或 openai")
    if model == key or any(c.isspace() for c in model):
        raise LibraryError("Embedding 模型名称无效")
    return _HTTPProvider(service, model, url, key, dimensions(), transport)


@dataclass(frozen=True, repr=False)
class _HTTPProvider:
    service: str
    model: str
    url: httpx.URL
    _key: str
    dimensions: int
    _transport: httpx.BaseTransport | None

    @property
    def model_id(self) -> str:
        # Identical deployment names on different hosts can refer to unrelated models.
        endpoint = hashlib.sha256(str(self.url).encode()).hexdigest()[:16]
        return f"{self.service}:{self.model}:{endpoint}"

    def embed(self, texts: list[str]) -> list[list[float]]:
        if (not isinstance(texts, list) or not texts
                or any(not isinstance(t, str) or not t.strip() for t in texts)):
            raise LibraryError("Embedding 输入必须是非空文本列表")
        try:
            with httpx.Client(transport=self._transport, timeout=60, follow_redirects=False) as client:
                if self.service == "volc" and self.url.path.endswith("/embeddings/multimodal"):
                    # Ark fuses all parts in a single multimodal request into one vector.
                    return [self._request(client, [text], multimodal=True)[0] for text in texts]
                return self._request(client, texts)
        except httpx.TimeoutException:
            raise LibraryError(f"{self.service} Embedding 请求超时") from None
        except (httpx.HTTPError, httpx.InvalidURL, OSError, ValueError, OverflowError):
            raise LibraryError(f"{self.service} Embedding 请求失败，请检查接口地址与网络") from None

    def _request(self, client, texts, multimodal=False):
        body = {
            "model": self.model,
            "encoding_format": "float",
            "input": [{"type": "text", "text": texts[0]}] if multimodal else texts,
        }
        if self.service == "volc" or self.model.startswith("text-embedding-3-"):
            body["dimensions"] = self.dimensions
        response = client.post(self.url, headers={"Authorization": f"Bearer {self._key}"}, json=body)
        if not response.is_success:
            code = response.status_code
            reason = "请检查密钥和模型权限" if code in (401, 403) else "请检查模型、维度、接口与额度"
            raise LibraryError(f"{self.service} Embedding HTTP {code}，{reason}")
        try:
            payload = response.json()
        except (ValueError, RecursionError):
            raise LibraryError("Embedding 接口未返回有效 JSON") from None
        if not isinstance(payload, dict) or payload.get("error") is not None:
            raise LibraryError("Embedding 接口返回异常")
        data = payload.get("data")
        if multimodal:
            if not isinstance(data, dict):
                raise LibraryError("方舟多模态 Embedding 响应格式错误")
            return validate_vectors([data.get("embedding")], 1, self.dimensions)
        if not isinstance(data, list) or len(data) != len(texts):
            raise LibraryError("Embedding 响应与输入数量不符")
        for i, item in enumerate(data):
            if not isinstance(item, dict) or type(item.get("index")) is not int or item["index"] != i:
                raise LibraryError("Embedding 响应索引缺失、重复或乱序")
        return validate_vectors([item.get("embedding") for item in data], len(texts), self.dimensions)
