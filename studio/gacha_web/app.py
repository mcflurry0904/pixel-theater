"""HTTP API for the local pixel pack workbench."""

from pathlib import Path
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, StrictInt

from studio import asset_lib
from studio.pack_gen.pipeline import STUDIO
from studio.pack_gen.service import PackError

from .export import pack
from .reroll import reroll
from .runs import candidate, detail, list_runs, load_run, pixel_file, run_directory, with_qa

STATIC = Path(__file__).with_name("static")


class Roll(BaseModel):
    prompt: str | None = Field(default=None, max_length=8192)
    idle_index: StrictInt | None = Field(default=None, ge=1)


class Point(BaseModel):
    x: StrictInt
    y: StrictInt


class Selection(BaseModel):
    selected: dict[str, StrictInt]
    positions: dict[str, Point] = Field(default_factory=dict)


def require_library():
    if not asset_lib.is_configured():
        raise HTTPException(503, "资产库尚未配置")


def library_call(operation, *args, **kwargs):
    try:
        return operation(*args, **kwargs)
    except asset_lib.LibraryError as exc:
        raise HTTPException(502, str(exc)) from None
    except Exception:
        # Third-party errors can include storage URLs or database credentials.
        raise HTTPException(502, "资产库请求失败，请检查服务配置与连接") from None


def create_app(runs=STUDIO / "runs", transport=None):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    root = Path(runs).resolve()

    def directory(run_id):
        try:
            return run_directory(root, run_id)
        except FileNotFoundError:
            raise HTTPException(404, "找不到这个批次") from None

    @app.middleware("http")
    async def local_requests(request: Request, call_next):
        # Do not let unrelated sites issue paid requests via a form or fetch.
        if request.method == "POST" or request.url.path == "/api/library/search":
            headers = request.headers
            origin = headers.get("origin")
            if (origin and urlsplit(origin).netloc != headers.get("host")) or headers.get("sec-fetch-site") == "cross-site":
                return JSONResponse({"detail": "仅允许同源请求"}, status_code=403)
            if request.method == "POST" and headers.get("content-type", "").split(";")[0] != "application/json":
                return JSONResponse({"detail": "请求需要 JSON"}, status_code=415)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Cache-Control"] = "no-store"
        return response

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

    @app.get("/api/library/status")
    def library_status():
        return {"configured": asset_lib.is_configured()}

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
        folder = directory(run_id)
        with httpx.Client(transport=transport, timeout=httpx.Timeout(180, connect=15)) as client:
            entry = reroll(folder, slot_id, body.prompt, body.idle_index, client)
        return with_qa(folder, entry)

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
