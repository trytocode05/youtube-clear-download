from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

import yt_dlp
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app.config import BASE_DIR, settings
from app.downloader import (
    detect_ffmpeg_location,
    get_bot_block_status,
    job_manager,
    run_extract_info,
    run_search,
    run_suggest,
)

STATIC_DIR = BASE_DIR / "static"


async def _cleanup_loop() -> None:
    while True:
        await asyncio.sleep(300)
        try:
            job_manager.cleanup_expired()
        except Exception:
            pass


@asynccontextmanager
async def lifespan(_app: FastAPI):
    task = asyncio.create_task(_cleanup_loop())
    try:
        yield
    finally:
        task.cancel()


app = FastAPI(
    title=settings.APP_NAME,
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(GZipMiddleware, minimum_size=500)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


def verify_access_key(
    x_access_key: str | None = Header(default=None),
    key: str | None = Query(default=None),
) -> None:
    if not settings.API_ACCESS_KEY:
        return
    provided = (x_access_key or key or "").strip()
    if provided != settings.API_ACCESS_KEY:
        raise HTTPException(
            status_code=401,
            detail="Sai hoặc thiếu mã truy cập (API_ACCESS_KEY).",
        )


class InfoRequest(BaseModel):
    url: str


class DownloadRequest(BaseModel):
    url: str
    mode: str = "mp3"  # mp3 | m4a | mp4
    bitrate: str = "320"
    height: int = 720


@app.get("/api/health")
async def health():
    cookie_diag = settings.cookies_diagnostics()
    bot_status = get_bot_block_status()
    return {
        "status": "ok",
        "app": settings.APP_NAME,
        "yt_dlp_version": yt_dlp.version.__version__,
        "ffmpeg_available": bool(detect_ffmpeg_location()),
        "cookies_configured": cookie_diag["configured"],
        "cookies_valid": cookie_diag["valid"],
        "cookies_has_auth": cookie_diag["has_auth_cookies"],
        "cookies_lines": cookie_diag["total_lines"],
        "cookies_source": cookie_diag["source"],
        "cookies_warning": cookie_diag["warning"],
        "bot_recently_blocked": bot_status["recently_blocked"],
        "pot_provider_configured": bool(settings.POT_PROVIDER_URL),
        "proxy_configured": bool(settings.PROXY_URL),
        "access_key_required": bool(settings.API_ACCESS_KEY),
        "active_jobs": job_manager.active_count(),
        "max_concurrent_jobs": settings.MAX_CONCURRENT_JOBS,
    }


@app.get("/api/suggest", dependencies=[Depends(verify_access_key)])
async def get_suggestions(
    q: str = Query(default="", max_length=120),
    limit: int = Query(default=8, ge=1, le=12),
):
    items = await run_suggest(q, limit=limit)
    return {"query": q, "suggestions": items}


@app.get("/api/search", dependencies=[Depends(verify_access_key)])
async def search_videos(
    q: str = Query(default="", min_length=1, max_length=120),
    limit: int = Query(default=8, ge=1, le=15),
):
    try:
        items = await run_search(q, limit=limit)
        return {"query": q, "results": items}
    except RuntimeError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/info", dependencies=[Depends(verify_access_key)])
async def get_info(payload: InfoRequest):
    try:
        data = await run_extract_info(payload.url)
        return data
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/download", dependencies=[Depends(verify_access_key)])
async def start_download(payload: DownloadRequest):
    try:
        job = job_manager.create_job(
            url=payload.url,
            mode=payload.mode,
            bitrate=payload.bitrate,
            height=payload.height,
        )
        return job.to_dict()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.get("/api/jobs/{job_id}", dependencies=[Depends(verify_access_key)])
async def get_job_status(job_id: str):
    job = job_manager.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Không tìm thấy tác vụ tải này.")
    return job.to_dict()


@app.get("/api/jobs/{job_id}/events", dependencies=[Depends(verify_access_key)])
async def stream_job_events(job_id: str, request: Request):
    job = job_manager.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Không tìm thấy tác vụ tải này.")

    async def event_generator():
        last_payload = ""
        while True:
            if await request.is_disconnected():
                break
            current = job_manager.get_job(job_id)
            if not current:
                break
            data = json.dumps(current.to_dict(), ensure_ascii=False)
            if data != last_payload:
                yield f"data: {data}\n\n"
                last_payload = data
            if current.status in ("ready", "error"):
                break
            await asyncio.sleep(0.35)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/api/jobs/{job_id}/file", dependencies=[Depends(verify_access_key)])
async def download_job_file(job_id: str):
    job = job_manager.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Tác vụ không tồn tại hoặc đã hết hạn.")
    if job.status != "ready" or not job.file_path:
        raise HTTPException(status_code=409, detail="File chưa sẵn sàng để tải.")

    file_path = Path(job.file_path)
    if not file_path.is_file():
        raise HTTPException(status_code=410, detail="File đã hết hạn và được dọn dẹp.")

    media_types = {
        ".mp3": "audio/mpeg",
        ".m4a": "audio/mp4",
        ".mp4": "video/mp4",
    }
    media_type = media_types.get(file_path.suffix.lower(), "application/octet-stream")
    encoded_name = quote(job.download_filename)
    ascii_fallback = f"download_{job.job_id}{file_path.suffix.lower()}"

    return FileResponse(
        path=str(file_path),
        media_type=media_type,
        headers={
            "Content-Disposition": (
                f'attachment; filename="{ascii_fallback}"; '
                f"filename*=UTF-8''{encoded_name}"
            )
        },
    )


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/manifest.json")
async def manifest():
    return FileResponse(
        str(STATIC_DIR / "manifest.json"),
        media_type="application/manifest+json",
    )


@app.get("/")
async def index():
    return FileResponse(str(STATIC_DIR / "index.html"))


@app.get("/404")
@app.get("/error")
async def error_page():
    return FileResponse(str(STATIC_DIR / "404.html"), status_code=404)


@app.exception_handler(StarletteHTTPException)
async def custom_http_exception_handler(request: Request, exc: StarletteHTTPException):
    if request.url.path.startswith("/api/"):
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
    if exc.status_code in (404, 500, 502, 503):
        return FileResponse(str(STATIC_DIR / "404.html"), status_code=exc.status_code)
    return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)


@app.exception_handler(Exception)
async def custom_unhandled_exception_handler(request: Request, _exc: Exception):
    if request.url.path.startswith("/api/"):
        return JSONResponse({"detail": "Internal server error"}, status_code=500)
    return FileResponse(str(STATIC_DIR / "404.html"), status_code=500)
