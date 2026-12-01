"""Burst GPU providers. All are scale-to-zero: nothing runs unless a paid (or
capped preview) batch is queued.

* RunPod Serverless (default for production): endpoint with min workers 0,
  max workers N, idle timeout ~5 s. One endpoint per data region.
* Modal: function with ``scaledown_window`` of a few seconds.
* Local: runs the worker pipeline in-process (dev, CI, concierge on your own GPU box).

Big batches are sharded into jobs of SEGMENTS_PER_GPU_JOB segments so the
provider fans out across many GPUs; turnaround is parallelism, not GPU speed.
"""

from __future__ import annotations

import logging
import threading
from typing import Callable, Protocol

import httpx

from vf_contracts import RenderJob, RenderJobResult

from .config import settings
from .models import DataRegion

log = logging.getLogger("gpu")


class GPUProvider(Protocol):
    name: str

    def submit(self, job: RenderJob, region: DataRegion) -> str: ...
    def status(self, job_id: str, region: DataRegion) -> str: ...   # queued|running|completed|failed|cancelled
    def cancel(self, job_id: str, region: DataRegion) -> None: ...


class RunPodServerless:
    name = "runpod"
    BASE = "https://api.runpod.ai/v2"
    _MAP = {"IN_QUEUE": "queued", "IN_PROGRESS": "running", "COMPLETED": "completed", "FAILED": "failed",
            "CANCELLED": "cancelled", "TIMED_OUT": "failed"}

    def __init__(self, client: httpx.Client | None = None) -> None:
        self.client = client or httpx.Client(timeout=30, headers={
            "Authorization": f"Bearer {settings.runpod_api_key}"})

    def _endpoint(self, region: DataRegion) -> str:
        ep = settings.runpod_endpoint_eu if region == DataRegion.EU else settings.runpod_endpoint_us
        if not ep:
            # Never silently fall back to another region: that would break the EU-only promise.
            raise RuntimeError(f"No RunPod endpoint configured for region {region.value}")
        return ep

    def submit(self, job: RenderJob, region: DataRegion) -> str:
        r = self.client.post(f"{self.BASE}/{self._endpoint(region)}/run",
                             json={"input": job.model_dump(mode="json"),
                                   "policy": {"executionTimeout": 6 * 3600 * 1000, "ttl": 24 * 3600 * 1000}})
        r.raise_for_status()
        return r.json()["id"]

    def status(self, job_id: str, region: DataRegion) -> str:
        r = self.client.get(f"{self.BASE}/{self._endpoint(region)}/status/{job_id}")
        r.raise_for_status()
        return self._MAP.get(r.json().get("status", ""), "running")

    def cancel(self, job_id: str, region: DataRegion) -> None:
        self.client.post(f"{self.BASE}/{self._endpoint(region)}/cancel/{job_id}").raise_for_status()


class ModalProvider:
    name = "modal"

    def _fn(self, region: DataRegion):
        import modal  # type: ignore
        app = "videofactory-gpu-worker-eu" if region == DataRegion.EU else "videofactory-gpu-worker"
        return modal.Function.from_name(app, "render")

    def submit(self, job: RenderJob, region: DataRegion) -> str:
        return self._fn(region).spawn(job.model_dump(mode="json")).object_id

    def status(self, job_id: str, region: DataRegion) -> str:
        import modal  # type: ignore
        try:
            modal.FunctionCall.from_id(job_id).get(timeout=0)
            return "completed"
        except TimeoutError:
            return "running"
        except Exception:
            return "failed"

    def cancel(self, job_id: str, region: DataRegion) -> None:
        import modal  # type: ignore
        modal.FunctionCall.from_id(job_id).cancel()


class LocalProvider:
    """In-process worker. ``inline=True`` runs synchronously (tests)."""

    name = "local"

    def __init__(self, on_result: Callable[[RenderJobResult], None] | None = None, inline: bool = False):
        self.on_result = on_result
        self.inline = inline
        self._jobs: dict[str, str] = {}

    def submit(self, job: RenderJob, region: DataRegion) -> str:
        from worker.pipeline import render_job  # vf-gpu-worker package

        job_id = f"local-{job.batch_id}-{len(self._jobs)}"
        local_job = job.model_copy(update={"callback_url": ""})  # results are applied in-process

        def go():
            self._jobs[job_id] = "running"
            try:
                result = render_job(local_job)
                self._jobs[job_id] = "completed"
                if self.on_result:
                    self.on_result(result)
            except Exception:
                log.exception("local render failed")
                self._jobs[job_id] = "failed"

        if self.inline:
            go()
        else:
            threading.Thread(target=go, daemon=True).start()
        return job_id

    def status(self, job_id: str, region: DataRegion) -> str:
        return self._jobs.get(job_id, "failed")

    def cancel(self, job_id: str, region: DataRegion) -> None:
        self._jobs[job_id] = "cancelled"


_provider: GPUProvider | None = None


def get_provider() -> GPUProvider:
    global _provider
    if _provider is None:
        if settings.gpu_provider == "runpod":
            _provider = RunPodServerless()
        elif settings.gpu_provider == "modal":
            _provider = ModalProvider()
        else:
            from .dispatch import apply_job_result_in_new_session
            _provider = LocalProvider(on_result=apply_job_result_in_new_session)
    return _provider


def set_provider(p: GPUProvider) -> None:
    global _provider
    _provider = p
