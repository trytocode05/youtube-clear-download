FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=7860

# Cài FFmpeg (chuyển mã MP3/ghép MP4) và Node.js (JS runtime cho yt-dlp giải mã YouTube)
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    nodejs \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY static ./static

# Đảm bảo quyền ghi cho môi trường non-root (UID 1000 trên Hugging Face Spaces)
RUN mkdir -p /app/tmp_downloads /app/cookies && \
    chmod -R 777 /app/tmp_downloads /app/cookies

EXPOSE 7860 8000

CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-7860}"]
