"""Bounded per-process production queue for the single-worker local workbench."""

import os
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from importlib.util import find_spec
from threading import Lock
from uuid import uuid4

import httpx
from fastapi import HTTPException

from studio.pack_gen.orders import compile_order
from studio.pack_gen.pipeline import produce
from studio.pack_gen.service import PackError

if find_spec("studio.asset_lib"):
    from studio import asset_lib
else:
    asset_lib = None


def _int_env(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return int(raw)


class Jobs:
    def __init__(self, root, transport):
        self.root, self.transport = root, transport
        self.max_images = _int_env("STUDIO_MAX_IMAGES", 40)
        self.max_lookups = _int_env("STUDIO_MAX_LOOKUPS", 128)
        self.pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="studio")
        self.lock = Lock()
        self.jobs = {}

    def start(self, order, **options):
        spec = compile_order(order, candidates=options["candidates"], max_slots=1024)
        if options["reuse_library"] or options["reuse_only"]:
            if len(spec["slots"]) > self.max_lookups:
                raise PackError(f"超出查库次数上限 {self.max_lookups}，请分批下单")
        options["max_lookups"] = self.max_lookups
        options["budget"] = min(options["budget"], self.max_images)
        if not any(options[k] for k in ("reuse_library", "import_only", "reuse_only")):
            count = spec["candidates"] * len(spec["slots"])
            if count > options["budget"]:
                raise PackError(f"需生成 {count} 张，超出预算上限")
        rows = {s["id"]: dict(slot=s["id"], done=0, total=0 if options["import_only"]
                             else spec["candidates"], passed=0, status="queued") for s in spec["slots"]}
        job_id = uuid4().hex
        info = dict(job_id=job_id, status="queued", run_id=None, error=None, progress=list(rows.values()))
        with self.lock:
            if sum(j["status"] in ("queued", "running") for j in self.jobs.values()) >= 8:
                raise HTTPException(429, "生产队列已满，请稍后重试")
            if len(self.jobs) >= 64:
                old = next(k for k, j in self.jobs.items() if j["status"] in ("failed", "completed"))
                del self.jobs[old]
            self.jobs[job_id] = info
        self.pool.submit(self._produce, order, options, info, rows)
        return {"job_id": job_id}

    def get(self, job_id):
        with self.lock:
            if job_id not in self.jobs:
                raise HTTPException(404, "订单任务不存在或已过期，请查看历史批次")
            return deepcopy(self.jobs[job_id])

    def _produce(self, order, options, info, rows):
        def progress(run_id, key, done, total, passed):
            with self.lock:
                info["run_id"] = run_id
                status = "running" if done < total else "completed" if passed or not total else "failed"
                rows[key].update(done=done, total=total, passed=passed, status=status)

        with self.lock:
            info["status"] = "running"
        try:
            with httpx.Client(transport=self.transport, timeout=httpx.Timeout(180, connect=15)) as client:
                folder = produce(order, runs=self.root, client=client, progress=progress, **options)
            with self.lock:
                info.update(status="completed", run_id=folder.name)
        except Exception as exc:
            safe = isinstance(exc, PackError) or (asset_lib and isinstance(exc, asset_lib.LibraryError))
            with self.lock:
                for row in rows.values():
                    if row["status"] == "running":
                        row["status"] = "failed"
                info.update(status="failed", error=str(exc) if safe else "订单失败，请检查文件和服务配置")
