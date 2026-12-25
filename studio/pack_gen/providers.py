"""One request produces one candidate. A provider error always stops the run."""

import base64
import os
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

    @property
    def landscape(self):
        return self.logical_size[0] > self.logical_size[1]


@dataclass(frozen=True)
class GeneratedImage:
    content: bytes
    model: str
    seed: int | None


class ImageProvider(ABC):
    supports_reference = False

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
        width, height = (1024, 576) if request.landscape else (768, 768)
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
            return GeneratedImage(content, self.model, data.get("seed", request.seed))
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
            "size": "2560x1440" if request.landscape else "2048x2048",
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
            return GeneratedImage(content, data.get("model") or self.model, item.get("seed"))
        except (ValueError, KeyError, IndexError, TypeError):
            raise PackError("volc 未返回有效的 b64_json 图片，请检查方舟生图模型权限与内容审核") from None


class Colab(ImageProvider):
    supports_reference = True

    def __init__(self, client):
        super().__init__(client)
        self.url = required("COLAB_WEBHOOK_URL")
        self.token = os.getenv("COLAB_WEBHOOK_TOKEN")
        try:
            url = httpx.URL(self.url)
        except httpx.InvalidURL:
            raise PackError("COLAB_WEBHOOK_URL 无效") from None
        if not url.host or not (url.scheme == "https" or
                                (url.scheme == "http" and url.host in ("localhost", "127.0.0.1", "::1"))):
            raise PackError("COLAB_WEBHOOK_URL 需要 HTTPS，回环地址允许本地 HTTP")

    def generate(self, request):
        width, height = (1024, 576) if request.landscape else (768, 768)
        body = {"prompt": request.prompt, "width": width, "height": height, "seed": request.seed}
        if request.reference:
            body["reference_b64"] = base64.b64encode(request.reference.read_bytes()).decode("ascii")
        response = post(self.client, "colab", self.url, self.token, body)
        model = response.headers.get("X-Model-Id") or os.getenv("COLAB_MODEL")
        if not model:
            raise PackError("colab 缺少 X-Model-Id 响应头，请使用配套脚本或指定 COLAB_MODEL")
        return GeneratedImage(response.content, model, request.seed)


PROVIDERS = {"hf": HuggingFace, "volc": Volcengine, "colab": Colab}
