FROM python:3.11-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
# Hash-pinned, exported from uv.lock (bun run lock).
RUN pip install --no-cache-dir --require-hashes -r requirements.txt

COPY recorder.py .
CMD ["python", "-u", "recorder.py"]
