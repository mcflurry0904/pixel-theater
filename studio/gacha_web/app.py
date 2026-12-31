"""HTTP API for the local pixel pack workbench."""

import base64
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, StrictBool, StrictInt

from studio.pack_gen.media import MAX_IMAGE_BYTES
from studio.pack_gen.pipeline import STUDIO
from studio.pack_gen.planner import plan_order
from studio.pixel_core.palettes import PALETTES
from studio.style_pack import GRID_PRESETS, KINDS, colors_for
from studio.pack_gen.service import PackError

from .export import atlas, pack
from .jobs import Jobs, asset_lib
from .reroll import append_candidate, reroll
from .runs import candidate, detail, list_runs, load_run, pixel_file, run_directory

STATIC = Path(__file__).with_name("static")


class Plan(BaseModel):
    prompt: str = Field(min_length=1, max_length=4096)
    style_pack: dict | str = Field(default_factory=dict)
    candidates: StrictInt = Field(default=2, ge=1, le=8)


class Order(BaseModel, extra="forbid"):
    order: dict
    provider: Literal["volc", "hf", "colab"] = "volc"
    candidates: StrictInt | None = Field(default=None, ge=1, le=8)
    budget: StrictInt = Field(default=40, ge=0)
    import_only: StrictBool = False
    reuse_library: StrictBool = False
    reuse_only: StrictBool = False
    reuse_threshold: float = Field(default=.88, ge=0, le=1, strict=True)


class Upload(BaseModel):
    png: str

    def data(self):
        try:
            return base64.b64decode(self.png.removeprefix("data:image/png;base64,"), validate=True)
        except ValueError:
            raise PackError("PNG 编码无效") from None


class Edit(Upload):
    index: StrictInt = Field(ge=1)


class Resize(BaseModel, extra="forbid"):
    index: StrictInt = Field(ge=1)
    width: StrictInt = Field(ge=1, le=512)
    height: StrictInt = Field(ge=1, le=512)


class Pull(BaseModel):
    asset_id: StrictInt = Field(gt=0)


class Roll(BaseModel):
    prompt: str | None = Field(default=None, max_length=8192)
    idle_index: StrictInt | None = Field(default=None, ge=1)
    provider: Literal["volc", "hf", "colab"] | None = None


class Point(BaseModel):
    x: StrictInt
    y: StrictInt


class Selection(BaseModel):
    selected: dict[str, StrictInt]
    positions: dict[str, Point] = Field(default_factory=dict)


def require_library():
    if not asset_lib or not asset_lib.is_configured():
        raise HTTPException(503, "资产库尚未配置")


def library_call(operation, *args, **kwargs):
    try:
        return operation(*args, **kwargs)
    except (asset_lib.ValidationError, PackError) as exc:
        raise HTTPException(400, str(exc)) from None
    except asset_lib.LibraryError as exc:
        raise HTTPException(502, str(exc)) from None
    except Exception:
        # Third-party errors can include storage URLs or database credentials.
        raise HTTPException(502, "资产库请求失败，请检查服务配置与连接") from None


def create_app(runs=STUDIO / "runs", transport=None):
    root = Path(runs).absolute()
    jobs = Jobs(root, transport)

    @asynccontextmanager
    async def lifespan(app):
        yield
        jobs.pool.shutdown(wait=True)

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)

    def directory(run_id):
        try:
            return run_directory(root, run_id)
        except FileNotFoundError:
            raise HTTPException(404, "找不到这个批次") from None

    @app.middleware("http")
    async def local_requests(request: Request, call_next):
        headers = request.headers
        opening = (request.method == "GET" and request.url.path == "/"
                   and headers.get("sec-fetch-mode") == "navigate"
                   and headers.get("sec-fetch-dest") == "document")
        origin = headers.get("origin") or headers.get("referer")
        try:
            external = origin and (urlsplit(origin).netloc != headers.get("host")
                                   or urlsplit(origin).scheme != request.url.scheme)
        except ValueError:
            external = True
        if not opening and (external or headers.get("sec-fetch-site") in ("cross-site", "same-site")):
            return JSONResponse({"detail": "仅允许同源请求"}, status_code=403)
        if request.method == "POST":
            if headers.get("content-type", "").split(";")[0] != "application/json":
                return JSONResponse({"detail": "请求需要 JSON"}, status_code=415)
            # Read a bounded body even when the client uses chunked transfer.
            upload = request.url.path.endswith(("/edit", "/import"))
            limit = MAX_IMAGE_BYTES * 4 // 3 + 2048 if upload else 1024 * 1024
            data = bytearray()
            async for chunk in request.stream():
                if len(data) + len(chunk) > limit:
                    return JSONResponse({"detail": "请求体过大"}, status_code=413)
                data.extend(chunk)
            request._body = bytes(data)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; "
            "frame-ancestors 'none'; base-uri 'none'; object-src 'none'"
        )
        response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request, exc):
        return JSONResponse({"detail": "参数缺失、类型或范围不正确，请检查表单"}, status_code=422)

    @app.exception_handler(PackError)
    async def pack_error(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=400)

    @app.exception_handler(KeyError)
    @app.exception_handler(ValueError)
    @app.exception_handler(OSError)
    async def file_error(request, exc):
        return JSONResponse({"detail": "批次文件缺失、格式异常或无法写入"}, status_code=422)

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    @app.get("/api/styles")
    def styles():
        return {"palettes": {name: colors_for(name) for name in PALETTES},
                "presets": GRID_PRESETS, "kinds": KINDS, "max_images": jobs.max_images}

    @app.post("/api/orders/plan")
    def plan(body: Plan):
        with httpx.Client(transport=transport, timeout=httpx.Timeout(90, connect=15)) as client:
            return plan_order(client, body.prompt, body.style_pack, body.candidates)

    @app.post("/api/orders", status_code=202)
    def order(body: Order):
        if body.reuse_library or body.reuse_only:
            if body.import_only:
                raise PackError("仅导入与查库复用不能同时开启")
            require_library()
        return jobs.start(**body.model_dump())

    @app.get("/api/jobs/{job_id}")
    def job_status(job_id: str):
        return jobs.get(job_id)

    @app.get("/api/library/assets/{asset_id}")
    def library_png(asset_id: int, download: bool = False):
        require_library()
        _, data = library_call(asset_lib.read_asset, asset_id)
        mode = "attachment" if download else "inline"
        return Response(data, media_type="image/png", headers={
            "Content-Disposition": f'{mode}; filename="asset_{asset_id}.pixel.png"'})

    @app.get("/api/library/status")
    def library_status():
        return {"configured": bool(asset_lib and asset_lib.is_configured())}

    @app.get("/api/library/search")
    def search_library(query: str, palette: str, perspective: str, grid_preset: str,
                       kind: str | None = None, top_k: int = Query(5, ge=1, le=100)):
        require_library()
        return library_call(asset_lib.search, query, palette=palette, perspective=perspective,
                            grid_preset=grid_preset, kind=kind, top_k=top_k)

    @app.get("/api/runs")
    def history():
        return list_runs(root)

    @app.get("/api/runs/{run_id}")
    def inspect_run(run_id: str):
        return detail(directory(run_id))

    @app.get("/api/runs/{run_id}/images/{slot_id}/{index}")
    def image(run_id: str, slot_id: str, index: int):
        folder = directory(run_id)
        spec, meta = load_run(folder)
        entry = candidate(spec, meta, slot_id, index)
        return FileResponse(pixel_file(folder, entry), media_type="image/png")

    @app.post("/api/runs/{run_id}/slots/{slot_id}/reroll")
    def redraw(run_id: str, slot_id: str, body: Roll):
        if jobs.max_images < 1:
            raise PackError("当前工作台的生图上限为 0")
        folder = directory(run_id)
        with httpx.Client(transport=transport, timeout=httpx.Timeout(180, connect=15)) as client:
            return reroll(folder, slot_id, body.prompt, body.idle_index, client, provider=body.provider)

    @app.post("/api/runs/{run_id}/slots/{slot_id}/import")
    def upload(run_id: str, slot_id: str, body: Upload):
        folder = directory(run_id)
        return append_candidate(folder, slot_id, "imported", png=body.data())

    @app.post("/api/runs/{run_id}/slots/{slot_id}/edit")
    def edit(run_id: str, slot_id: str, body: Edit):
        folder = directory(run_id)
        return append_candidate(folder, slot_id, "edited", png=body.data(), index=body.index)

    @app.post("/api/runs/{run_id}/slots/{slot_id}/resize")
    def resize(run_id: str, slot_id: str, body: Resize):
        return append_candidate(directory(run_id), slot_id, "resized", index=body.index,
                                target_size=[body.width, body.height])

    @app.post("/api/runs/{run_id}/slots/{slot_id}/reuse")
    def reuse(run_id: str, slot_id: str, body: Pull):
        require_library()
        folder = directory(run_id)
        return library_call(append_candidate, folder, slot_id, "library", asset_id=body.asset_id)

    @app.post("/api/runs/{run_id}/atlas")
    def export_atlas(run_id: str, body: Selection):
        path = atlas(directory(run_id), **body.model_dump())
        return FileResponse(path, filename=path.name, media_type="application/zip")

    def export_selection(run_id, body):
        return pack(directory(run_id), **body.model_dump())

    @app.post("/api/runs/{run_id}/export")
    def export_pack(run_id: str, body: Selection):
        path = export_selection(run_id, body)
        return FileResponse(path, filename=path.name, media_type="application/zip")

    @app.post("/api/runs/{run_id}/commit")
    def commit_pack(run_id: str, body: Selection):
        require_library()
        path = export_selection(run_id, body)
        return library_call(asset_lib.commit, path)

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app
