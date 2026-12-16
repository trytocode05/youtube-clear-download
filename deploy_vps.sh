#!/usr/bin/env bash
set -e

echo "=========================================="
echo "   CleanTube - One-Click VPS Deploy"
echo "=========================================="

# 1. Cài Docker nếu VPS chưa có
if ! command -v docker >/dev/null 2>&1; then
    echo "[1/4] Dang cai dat Docker..."
    curl -fsSL https://get.docker.com | sh
fi

# 2. Tạo file .env nếu chưa tồn tại
if [ ! -f ".env" ]; then
    echo "[2/4] Tao file .env tu .env.example..."
    cp .env.example .env
else
    echo "[2/4] Da co file .env, giu nguyen cau hinh."
fi

# 3. Tạo thư mục cookies và tmp_downloads
mkdir -p cookies tmp_downloads

# 4. Build và khởi chạy container
echo "[3/4] Dang build va khoi chay CleanTube..."
docker compose up -d --build

PORT=$(grep -E '^PORT=' .env | cut -d '=' -f2 | tr -d '\r')
PORT=${PORT:-8000}
SERVER_IP=$(curl -s ifconfig.me || hostname -I | awk '{print $1}')

echo "=========================================="
echo "[4/4] HOAN TAT!"
echo "Truy cap web tai: http://${SERVER_IP}:${PORT}"
echo "Xem log:          docker compose logs -f"
echo "Cap nhat yt-dlp:  docker compose build --no-cache && docker compose up -d"
echo "=========================================="
