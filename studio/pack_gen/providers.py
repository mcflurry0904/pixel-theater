"""One request produces one candidate. A provider error always stops the run."""

import base64
import os
import math
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

import httpx

from .service import ARK, PackError, post, required


@dataclass(frozen=True)
class ImageRequest:
    prompt: str
    logical_size: tuple[int, int]
    seed: int
    reference: Path | None = None
    negative_prompt: str | None = None
    bg_color: str | None = None

    def render_size(self, long_edge=1024):
        w, h = self.logical_size
        if w == h:
            return (768, 768) if long_edge == 1024 else (2048, 2048)
        ratio = max(w, h) / min(w, h)
        if ratio > 4:
            raise PackError("生图宽高比超出 1:4 至 4:1，请按帧或分块下单")
        ark = long_edge == 2560
        if ark:
            long_edge = max(long_edge, math.ceil(math.sqrt(3686400 * ratio) / 8) * 8)
        short = round(long_edge / ratio / 8) * 8
        if ark:
            short = max(short, math.ceil(3686400 / long_edge / 8) * 8)
        return (long_edge, short) if w > h else (short, long_edge)


@dataclass(frozen=True)
class GeneratedImage:
    content: bytes
    model: str
    seed: int | None


def checked_result(content, model, seed, token):
    # Treat upstream metadata as untrusted, including successful responses.
    if (not isinstance(model, str) or not model or len(model) > 256 or not model.isprintable()
            or (token and token in model) or (seed is not None and type(seed) is not int)):
        raise PackError("生图通道返回无效模型或种子信息")
    return GeneratedImage(content, model, seed)


class ImageProvider(ABC):
    supports_reference = False
    compact_prompt = False

    def __init__(self, client):
        self.client = client

    @abstractmethod
    def generate(self, request: ImageRequest) -> GeneratedImage:
        """Return the actual encoded image, the model and the seed if supported."""


class HuggingFace(ImageProvider):
    def __init__(self, client):
        super().__init__(client)
        self.token = required("HF_TOKEN_FOR_CODEX")
        self.model = "black-forest-labs/FLUX.1-schnell"

    def generate(self, request):
        width, height = request.render_size()
        # HF Inference Providers maps FLUX.1-schnell to fal-ai/flux/schnell.
        url = "https://router.huggingface.co/fal-ai/fal-ai/flux/schnell"
        response = post(self.client, "hf", url, self.token, {
            "prompt": request.prompt, "seed": request.seed, "num_images": 1,
            "image_size": {"width": width, "height": height},
            "sync_mode": True, "output_format": "png",
        })
        try:
            data = response.json()
            mime, encoded = data["images"][0]["url"].split(",", 1)
            if mime not in ("data:image/png;base64", "data:image/jpeg;base64"):
                raise ValueError
            content = base64.b64decode(encoded, validate=True)
            return checked_result(content, self.model, data.get("seed", request.seed), self.token)
        except (KeyError, ValueError, IndexError, AttributeError, TypeError):
            raise PackError("hf 未返回有效的同步图片数据") from None


class Volcengine(ImageProvider):
    supports_reference = True

    def __init__(self, client):
        super().__init__(client)
        self.token = required("VOLCENGINE_API_KEY")
        self.model = os.getenv("VOLCENGINE_IMAGE_MODEL") or "doubao-seedream-4-0-20260415"

    def generate(self, request):
        # Seedream 4.x has no controllable seed. Do not claim one in provenance.
        body = {
            "model": self.model, "prompt": request.prompt,
            "size": "x".join(map(str, request.render_size(2560))),
            "sequential_image_generation": "disabled",
            "response_format": "b64_json", "watermark": False,
        }
        if request.reference:
            mime = "image/png" if request.reference.suffix == ".png" else "image/jpeg"
            encoded = base64.b64encode(request.reference.read_bytes()).decode("ascii")
            body["image"] = f"data:{mime};base64,{encoded}"
        response = post(self.client, "volc", ARK + "/images/generations", self.token, body)
        try:
            data = response.json()
            item = data["data"][0]
            content = base64.b64decode(item["b64_json"], validate=True)
            return checked_result(content, data.get("model") or self.model, item.get("seed"), self.token)
        except (ValueError, KeyError, IndexError, TypeError):
            raise PackError("volc 未返回有效的 b64_json 图片，请检查方舟生图模型权限与内容审核") from None


class Colab(ImageProvider):
    supports_reference = True
    compact_prompt = True

    def __init__(self, client):
        super().__init__(client)
        self.url = required("COLAB_WEBHOOK_URL")
        self.token = os.getenv("COLAB_WEBHOOK_TOKEN", "").strip()
        if not self.token:
            raise PackError("缺少环境变量 COLAB_WEBHOOK_TOKEN，请填写与 Colab 单元格一致的随机 API 令牌")
        try:
            url = httpx.URL(self.url)
        except httpx.InvalidURL:
            raise PackError("COLAB_WEBHOOK_URL 无效") from None
        if not url.host or not (url.scheme == "https" or
                                (url.scheme == "http" and url.host in ("localhost", "127.0.0.1", "::1"))):
            raise PackError("COLAB_WEBHOOK_URL 需要 HTTPS，回环地址允许本地 HTTP")

    def generate(self, request):
        width, height = request.render_size()
        body = {"prompt": request.prompt, "width": width, "height": height, "seed": request.seed}
        if request.negative_prompt:
            body["negative_prompt"] = request.negative_prompt
        if request.bg_color:
            body["bg_color"] = request.bg_color
        if request.reference:
            body["reference_b64"] = base64.b64encode(request.reference.read_bytes()).decode("ascii")
        response = post(self.client, "colab", self.url, self.token, body)
        model = response.headers.get("X-Model-Id") or os.getenv("COLAB_MODEL")
        if not model:
            raise PackError("colab 缺少 X-Model-Id 响应头，请使用配套脚本或指定 COLAB_MODEL")
        return checked_result(response.content, model, request.seed, self.token)


PROVIDERS = {"hf": HuggingFace, "volc": Volcengine, "colab": Colab}
