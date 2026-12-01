import os
import tempfile

# Settings are read at import time, so configure the environment first.
_tmp = tempfile.mkdtemp(prefix="vf_api_test_")
os.environ.update({
    "DATABASE_URL": f"sqlite:///{_tmp}/test.db",
    "CELERY_ALWAYS_EAGER": "1",
    "STORAGE_BACKEND": "local",
    "LOCAL_STORAGE_ROOT": f"{_tmp}/storage",
    "GPU_PROVIDER": "local",
    "VF_ENGINE_MODE": "mock",
    "VF_X264_PRESET": "ultrafast",
    "VF_SCRATCH_DIR": _tmp,
    "STRIPE_SECRET_KEY": "sk_test_dummy",
    "STRIPE_WEBHOOK_SECRET": "whsec_test_secret",
    "VF_CALLBACK_SECRET": "cb_secret",
    "ADMIN_TOKEN": "admin_token",
    "SEGMENTS_PER_GPU_JOB": "3",
    "PREVIEW_SEGMENTS": "2",
})
