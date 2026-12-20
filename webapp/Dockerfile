# ── Stage 1: Build React frontend ────────────────────────────────────────────
# The output (dist/, version.txt) is plain static files, identical for every
# architecture, so this stage runs once on the build machine's own platform.
# Emulating it for arm64 under QEMU was slow and could crash the install with
# "qemu: uncaught target signal 4 (Illegal instruction)", hanging the CI build.
# bun installs from the committed bun.lock (--frozen-lockfile: fail rather than
# change it).
FROM --platform=$BUILDPLATFORM oven/bun:1-alpine AS frontend
WORKDIR /frontend
COPY frontend/package.json frontend/bun.lock ./
RUN bun install --frozen-lockfile
COPY frontend/ ./
RUN bun run build
# Hand the same version to the backend stage, so both report one number.
RUN bun -e "process.stdout.write(require('./package.json').version)" > /version.txt

# ── Stage 2: Python backend ───────────────────────────────────────────────────
FROM python:3.15-slim
# Unbuffered, so log lines reach `docker compose logs` as they happen instead
# of sitting in a buffer until it fills or the process exits.
ENV PYTHONUNBUFFERED=1
WORKDIR /app
# Hash-pinned, exported from uv.lock (bun run lock).
COPY requirements.txt .
RUN pip install --no-cache-dir --require-hashes -r requirements.txt
COPY openring/face_models.py ./openring/face_models.py
RUN python -m openring.face_models
COPY openring/ ./openring/
COPY --from=frontend /version.txt ./version.txt
COPY --from=frontend /frontend/dist ./static
CMD ["uvicorn", "openring.app:app", "--host", "0.0.0.0", "--port", "8080"]
