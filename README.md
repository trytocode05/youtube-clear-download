---
title: CleanTube
emoji: 🎵
colorFrom: blue
colorTo: indigo
sdk: docker
app_port: 7860
pinned: false
---

# CleanTube — Web Tải YouTube sang MP3 / M4A / MP4 Sạch 100%

Web app tự chủ, không quảng cáo, không pop-up/redirect, xây dựng bằng **FastAPI + yt-dlp + FFmpeg**. Hỗ trợ chạy trực tiếp trên máy cá nhân hoặc deploy lên VPS bằng Docker.

## Tính năng chính
- Tải **Audio**: MP3 (320 / 192 / 128 kbps) và **M4A gốc** (không nén lại, giữ 100% chất lượng, siêu nhanh).
- Tải **Video**: MP4 nhiều độ phân giải có sẵn (360p → 4K, tự ghép hình + tiếng bằng FFmpeg).
- Theo dõi tiến trình tải & chuyển đổi theo thời gian thực (**SSE**).
- Tự động dọn file tạm định kỳ (`FILE_TTL_MINUTES`).
- Hỗ trợ **`cookies.txt`**, **Proxy**, giới hạn tải đồng thời và **mã truy cập (`API_ACCESS_KEY`)** cho VPS.

---

## 1. Chạy nhanh trên Windows (Local)
Click đúp vào file `start_local.bat` — script sẽ tự tạo `.venv`, cài thư viện, chạy server và mở trình duyệt tại `http://localhost:8000`.

---

## 2. Deploy lên VPS bằng Docker (Khuyên dùng)

1. Copy mã nguồn lên VPS và tạo file `.env` từ mẫu:
   ```bash
   cp .env.example .env
   mkdir -p cookies tmp_downloads
   ```
2. Chỉnh `.env`:
   - Đặt `API_ACCESS_KEY=mat_khau_cua_ban` nếu muốn chỉ riêng bạn sử dụng được web.
   - Cấu hình `COOKIES_FILE` và/hoặc `PROXY_URL` (xem mục 3 bên dưới).
3. Khởi chạy bằng Docker Compose:
   ```bash
   docker compose up -d --build
   ```
4. Trỏ Nginx/Caddy reverse proxy tới `http://127.0.0.1:8000` (nếu dùng Nginx, thêm `proxy_buffering off;` cho đường dẫn `/api/jobs/` để thanh tiến trình SSE chạy mượt theo thời gian thực).

---

## 3. Lưu ý quan trọng khi chạy trên VPS (Tránh bị YouTube chặn IP)
YouTube thường xuyên chặn IP của các nhà cung cấp VPS (AWS, GCP, DigitalOcean, Vultr, Hetzner...) với lỗi *"Sign in to confirm you're not a bot"*. Để khắc phục triệt để:

1. **Gắn `cookies.txt`:**
   - Mở trình duyệt ở chế độ ẩn danh, đăng nhập một tài khoản YouTube phụ, vào `youtube.com`.
   - Dùng extension xuất cookies định dạng Netscape (ví dụ: *Get cookies.txt LOCALLY*) lưu thành `cookies/cookies.txt` trên VPS.
   - Đóng tab ẩn danh đó lại để YouTube không xoay vòng session cookie.
2. **Hoặc gắn Proxy dân cư (`PROXY_URL`):**
   - Điền `PROXY_URL=http://user:pass@ip:port` hoặc `socks5://user:pass@ip:port` trong `.env`.
3. **Cập nhật `yt-dlp` định kỳ:**
   - Khi YouTube đổi thuật toán, chỉ cần chạy lại `docker compose build --no-cache && docker compose up -d` để lấy bản `yt-dlp` mới nhất.
