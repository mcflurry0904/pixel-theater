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
import io
import os
import secrets
from threading import Lock

from PIL import Image, ImageOps

BASE = "stabilityai/stable-diffusion-xl-base-1.0"
LORA = "nerijs/pixel-art-xl"
MODEL = f"{BASE}+{LORA}"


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
    edit_pipe = AutoPipelineForImage2Image.from_pipe(text_pipe)

    def render(prompt, width, height, seed, reference):
        kwargs = {
            "prompt": prompt, "generator": torch.Generator(device="cuda").manual_seed(seed),
            "negative_prompt": "photograph, 3d render, watermark, labels, typography, collage",
            "num_inference_steps": 25, "guidance_scale": 7.0,
        }
        if reference is None:
            return text_pipe(width=width, height=height, **kwargs).images[0]
        return edit_pipe(image=reference, strength=0.65, **kwargs).images[0]

    return render


def create_app(render, token):
    from fastapi import FastAPI, HTTPException, Request, Response

    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    gpu_lock = Lock()

    @app.middleware("http")
    async def authenticate(request: Request, call_next):
        auth = request.headers.get("authorization", "").encode()
        if not secrets.compare_digest(auth, f"Bearer {token}".encode()):
            return Response(status_code=401)
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > 33 * 1024**2:
                return Response(status_code=413)
            data.extend(chunk)
        request._body = bytes(data)
        return await call_next(request)

    @app.post("/generate")
    def generate(body: dict):
        try:
            prompt, seed = body["prompt"], body["seed"]
            width, height = body["width"], body["height"]
            if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 8192:
                raise ValueError
            if type(seed) is not int or not 0 <= seed < 2 ** 31:
                raise ValueError
            if (any(type(n) is not int or not 128 <= n <= 1536 or n % 8 for n in (width, height))
                    or max(width, height) > 4 * min(width, height) or width * height > 1024 ** 2):
                raise ValueError
            reference = None
            if "reference_b64" in body:
                data = base64.b64decode(body["reference_b64"], validate=True)
                with Image.open(io.BytesIO(data), formats=["PNG", "JPEG"]) as image:
                    if image.width * image.height > 16_777_216:
                        raise ValueError
                    rgba = image.convert("RGBA")
                    plate = Image.new("RGB", image.size, "white")
                    plate.paste(rgba, mask=rgba.getchannel("A"))
                    reference = ImageOps.pad(plate, (width, height), color="white",
                                             method=Image.Resampling.NEAREST)
        except (TypeError, KeyError, ValueError, OSError, Image.DecompressionBombError):
            raise HTTPException(422, "Invalid generation parameters") from None
        # FastAPI runs this handler on worker threads sharing one GPU pipeline.
        with gpu_lock:
            image = render(prompt, width, height, seed, reference)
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
