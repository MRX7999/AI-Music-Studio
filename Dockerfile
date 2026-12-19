# AI Music Studio — isolated container image (Linux / headless MCP / Docker Compose)
# On macOS Apple Silicon, prefer the native App Container inside AI Music Studio.app
# so ACE-Step 1.5, Demucs, Whisper, and Z-Image run with full Metal/MLX GPU acceleration.
FROM python:3.12-slim

ARG INSTALL_PRESET=""

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    AMS_PROJECT_ROOT=/music \
    AMS_CONTAINER_DIR=/container \
    HF_HOME=/container/cache/huggingface \
    PATH="/container/bin:${PATH}"

RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
        ffmpeg \
        git \
        libsndfile1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements-engine.txt /app/requirements-engine.txt
RUN pip install --no-cache-dir -r /app/requirements-engine.txt

COPY studio /app/studio
COPY studio_mcp.py /app/studio_mcp.py
RUN chmod +x /app/studio_mcp.py \
    && mkdir -p /music /container \
    && if [ -n "$INSTALL_PRESET" ]; then python3 -m studio.container install --preset "$INSTALL_PRESET"; fi

VOLUME ["/music", "/container"]

# Default entrypoint exposes the zero-dependency MCP stdio server for any AI host
# (override command to run `python3 -m studio.container ...` or `python3 -m studio.engine_server`).
ENTRYPOINT ["python3", "/app/studio_mcp.py", "--project", "/music"]
