"""RunPod Serverless entrypoint.

RunPod Serverless gives the "zero idle burn" property natively: configure the
endpoint with min workers = 0 and a short idle timeout (e.g. 5 s), and workers
only exist while jobs are queued. Models are loaded lazily on first use and
stay warm for consecutive jobs on the same worker.
"""

from __future__ import annotations

import logging

from vf_contracts import RenderJob

from .pipeline import render_job

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def handler(event: dict) -> dict:
    job = RenderJob.model_validate(event["input"])
    return render_job(job).model_dump()


if __name__ == "__main__":
    import runpod  # type: ignore

    runpod.serverless.start({"handler": handler})
