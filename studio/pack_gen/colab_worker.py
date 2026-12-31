"""Standalone GPU worker for Google Colab. No repository checkout is needed.

Select a GPU runtime (T4 or larger), upload this file to /content and run:

    %pip -q install -U diffusers transformers accelerate peft safetensors pyngrok fastapi uvicorn
    import os, getpass
    os.environ["NGROK_AUTHTOKEN"] = getpass.getpass("ngrok account token: ")
    os.environ["COLAB_WEBHOOK_TOKEN"] = getpass.getpass("Choose a long random API token: ")
    !python -u /content/colab_worker.py

Keep that cell running. On the CLI machine set COLAB_WEBHOOK_URL to the printed
HTTPS URL and COLAB_WEBHOOK_TOKEN to the same API token. Never send the ngrok
account token to the CLI. Stop the cell and disconnect the runtime when finished.
"""

import base64
import inspect
import io
import os
import re
import secrets
from threading import Lock

from PIL import Image, ImageOps

BASE = "stabilityai/stable-diffusion-xl-base-1.0"
LORA = "nerijs/pixel-art-xl"
MODEL = f"{BASE}+{LORA}"
DEFAULT_NEGATIVE = (
    "photograph, 3d render, blurry, anti-aliased, gradients, watermark, "
    "labels, typography, collage, sprite sheet"
)


class OOMError(RuntimeError):
    """Raised when the CUDA device runs out of memory."""


def _parse_rgb(value):
    if not isinstance(value, str) or not re.fullmatch(r"#?[0-9a-fA-F]{6}", value.strip()):
        raise ValueError("Invalid bg_color")
    raw = bytes.fromhex(value.strip().lstrip("#"))
    return (raw[0], raw[1], raw[2])


def _pad_color(rgba: Image.Image, bg_color, prompt: str) -> tuple[int, int, int]:
    if bg_color is not None:
        return _parse_rgb(bg_color)
    w, h = rgba.size
    corners = []
    for x, y in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1)):
        r, g, b, a = rgba.getpixel((x, y))
        if a >= 128:
            corners.append((r, g, b))
    if corners:
        return tuple(sorted(ch)[len(ch) // 2] for ch in zip(*corners))
    if re.search(r"#00ff00|\bgreen\b", prompt, re.I):
        return (0, 255, 0)
    return (255, 0, 255)


def load_model():
    import torch
    from diffusers import AutoencoderKL, AutoPipelineForImage2Image, AutoPipelineForText2Image

    if not torch.cuda.is_available():
        raise RuntimeError("Select a GPU runtime in Colab first")
    vae = AutoencoderKL.from_pretrained("madebyollin/sdxl-vae-fp16-fix", torch_dtype=torch.float16)
    text_pipe = AutoPipelineForText2Image.from_pretrained(
        BASE, vae=vae, torch_dtype=torch.float16, variant="fp16", use_safetensors=True,
    )
    text_pipe.load_lora_weights(LORA, weight_name="pixel-art-xl.safetensors")
    text_pipe.to("cuda")
    if hasattr(text_pipe, "enable_vae_slicing"):
        text_pipe.enable_vae_slicing()
    if hasattr(text_pipe, "enable_attention_slicing"):
        text_pipe.enable_attention_slicing()
    edit_pipe = AutoPipelineForImage2Image.from_pipe(text_pipe)

    def render(prompt, width, height, seed, reference, negative_prompt=None):
        kwargs = {
            "prompt": prompt,
            "generator": torch.Generator(device="cuda").manual_seed(seed),
            "negative_prompt": negative_prompt or DEFAULT_NEGATIVE,
            "num_inference_steps": 25,
            "guidance_scale": 7.0,
        }
        try:
            if reference is None:
                return text_pipe(width=width, height=height, **kwargs).images[0]
            return edit_pipe(image=reference, strength=0.65, **kwargs).images[0]
        except torch.cuda.OutOfMemoryError as exc:
            torch.cuda.empty_cache()
            raise OOMError("CUDA out of memory") from exc

    return render


def create_app(render, token):
    from fastapi import FastAPI, HTTPException, Request, Response
    from starlette.concurrency import run_in_threadpool

    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    gpu_lock = Lock()
    accepts_negative = len(inspect.signature(render).parameters) >= 6

    @app.middleware("http")
    async def authenticate(request: Request, call_next):
        auth = request.headers.get("authorization", "").encode()
        if not secrets.compare_digest(auth, f"Bearer {token}".encode()):
            return Response(status_code=401)
        return await call_next(request)

    @app.post("/generate")
    async def generate(request: Request):
        import json

        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > 33 * 1024**2:
                return Response(status_code=413)
            data.extend(chunk)
        try:
            body = json.loads(data)
            if not isinstance(body, dict):
                raise ValueError
            prompt, seed = body["prompt"], body["seed"]
            width, height = body["width"], body["height"]
            if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 8192:
                raise ValueError
            if type(seed) is not int or not 0 <= seed < 2 ** 31:
                raise ValueError
            if (any(type(n) is not int or not 128 <= n <= 1536 or n % 8 for n in (width, height))
                    or max(width, height) > 4 * min(width, height) or width * height > 1024 ** 2):
                raise ValueError
            negative_prompt = body.get("negative_prompt")
            if negative_prompt is not None and (not isinstance(negative_prompt, str) or len(negative_prompt) > 4096):
                raise ValueError
            bg_color = body.get("bg_color")
            if bg_color is not None:
                _parse_rgb(bg_color)
            reference = None
            if "reference_b64" in body:
                raw_ref = base64.b64decode(body["reference_b64"], validate=True)
                with Image.open(io.BytesIO(raw_ref), formats=["PNG", "JPEG"]) as image:
                    if image.width * image.height > 16_777_216:
                        raise ValueError
                    rgba = image.convert("RGBA")
                    pad_rgb = _pad_color(rgba, bg_color, prompt)
                    plate = Image.new("RGB", image.size, pad_rgb)
                    plate.paste(rgba, mask=rgba.getchannel("A"))
                    reference = ImageOps.pad(plate, (width, height), color=pad_rgb,
                                             method=Image.Resampling.NEAREST)
        except (TypeError, KeyError, ValueError, OSError, Image.DecompressionBombError):
            raise HTTPException(422, "Invalid generation parameters") from None

        def _invoke():
            with gpu_lock:
                if accepts_negative:
                    return render(prompt, width, height, seed, reference, negative_prompt)
                return render(prompt, width, height, seed, reference)

        try:
            image = await run_in_threadpool(_invoke)
        except Exception as exc:
            if isinstance(exc, OOMError) or type(exc).__name__ == "OutOfMemoryError":
                return Response("GPU out of memory", status_code=503)
            raise
        output = io.BytesIO()
        image.save(output, format="PNG")
        return Response(output.getvalue(), media_type="image/png", headers={"X-Model-Id": MODEL})

    return app


def main():
    import uvicorn
    from pyngrok import ngrok

    token = os.environ["COLAB_WEBHOOK_TOKEN"].strip()
    if len(token) < 16 or not token.isascii():
        raise ValueError("Use a random ASCII webhook token of at least 16 characters")
    ngrok.set_auth_token(os.environ["NGROK_AUTHTOKEN"])
    app = create_app(load_model(), token)
    tunnel = ngrok.connect(7860, bind_tls=True, inspect=False)
    try:
        print(f"COLAB_WEBHOOK_URL={tunnel.public_url}/generate", flush=True)
        uvicorn.run(app, host="127.0.0.1", port=7860, access_log=False)
    finally:
        ngrok.disconnect(tunnel.public_url)


if __name__ == "__main__":
    main()
