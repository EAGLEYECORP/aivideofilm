"""Alternative deployment on Modal (scale-to-zero GPU functions).

    modal deploy services/gpu-worker/worker/modal_app.py

The API's ModalProvider calls ``render.spawn(job_dict)``.
"""

from __future__ import annotations

import modal  # type: ignore

image = modal.Image.from_dockerfile("services/gpu-worker/Dockerfile.gpu", context_dir=".")
app = modal.App("videofactory-gpu-worker", image=image)


@app.function(gpu="L40S", timeout=60 * 60 * 6, scaledown_window=10,
              secrets=[modal.Secret.from_name("videofactory-worker")])
def render(job: dict) -> dict:
    from vf_contracts import RenderJob
    from worker.pipeline import render_job

    return render_job(RenderJob.model_validate(job)).model_dump()
