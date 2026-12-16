FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=7860 \
    DENO_INSTALL=/usr/local \
    DENO_V8_FLAGS=--max-old-space-size=256 \
    MAX_CONCURRENT_JOBS=1

# Cài FFmpeg (chuyển mã MP3/ghép MP4), curl & unzip (để cài Deno)
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    curl \
    unzip \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Cài QuickJS-NG (siêu nhẹ ~1.5MB cho 0.1 vCPU) + Deno (dự phòng)
RUN curl -fsSL https://github.com/quickjs-ng/quickjs/releases/latest/download/qjs-linux-x86_64 -o /usr/local/bin/qjs && \
    chmod +x /usr/local/bin/qjs && \
    /usr/local/bin/qjs --version || true
RUN curl -fsSL https://deno.land/install.sh | sh && deno --version

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -U -r requirements.txt

COPY app ./app
COPY static ./static

# Đảm bảo quyền ghi cho môi trường non-root
RUN mkdir -p /app/tmp_downloads /app/cookies && \
    chmod -R 777 /app/tmp_downloads /app/cookies

EXPOSE 7860 8000 10000

CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-7860}"]
