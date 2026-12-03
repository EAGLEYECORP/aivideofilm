# API + Celery (CPU) image. Includes FFmpeg for module assembly and Kokoro-on-CPU
# pronunciation previews are optional (install `kokoro` to enable real audio).
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg fonts-inter fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY packages/contracts packages/contracts
COPY services/director services/director
COPY services/gpu-worker services/gpu-worker
COPY services/api services/api
RUN pip install --no-cache-dir -e packages/contracts -e services/director -e services/gpu-worker -e services/api
WORKDIR /app/services/api
# Hosts like Render/Fly inject $PORT; default to 8000 locally.
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*'"]
