from __future__ import annotations

import asyncio
import gc
import json
import re
import shutil
import subprocess
import threading
import time
import urllib.parse
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yt_dlp

from app.config import settings

ALLOWED_YOUTUBE_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtu.be",
    "www.youtu.be",
}

VALID_AUDIO_BITRATES = {"128", "192", "256", "320"}
VALID_VIDEO_HEIGHTS = {360, 480, 720, 1080, 1440, 2160}

# Simple in-memory TTL cache for suggest & search queries
_QUERY_CACHE: dict[str, tuple[float, Any]] = {}
_CACHE_TTL_SECONDS = 90

# Cache resolved direct audio stream URLs for 15 minutes so /api/download
# doesn't have to re-run yt-dlp + Deno a second time after /api/info
_STREAM_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_STREAM_CACHE_TTL = 900

# In-flight background pre-resolve events keyed by video_id so download jobs
# can wait for and reuse an already-running extraction instead of duplicating CPU work
_PRE_RESOLVE_LOCK = threading.Lock()
_PRE_RESOLVE_EVENTS: dict[str, threading.Event] = {}
_PRE_RESOLVE_SEM = threading.Semaphore(1)


def _extract_video_id(url: str) -> str | None:
    m = re.search(r"(?:v=|youtu\.be/|shorts/)([A-Za-z0-9_-]{11})", url or "")
    return m.group(1) if m else None


def _stream_cache_set(video_id: str, data: dict[str, Any]) -> None:
    if not video_id:
        return
    if len(_STREAM_CACHE) > 80:
        now = time.time()
        for k in list(_STREAM_CACHE.keys()):
            if _STREAM_CACHE[k][0] <= now:
                _STREAM_CACHE.pop(k, None)
    _STREAM_CACHE[video_id] = (time.time() + _STREAM_CACHE_TTL, data)


def _stream_cache_get(url: str) -> dict[str, Any] | None:
    vid = _extract_video_id(url)
    if not vid:
        return None
    item = _STREAM_CACHE.get(vid)
    if not item:
        return None
    expires_at, data = item
    if time.time() > expires_at:
        _STREAM_CACHE.pop(vid, None)
        return None
    return data


def _cache_get(key: str) -> Any | None:
    item = _QUERY_CACHE.get(key)
    if not item:
        return None
    expires_at, value = item
    if time.time() > expires_at:
        _QUERY_CACHE.pop(key, None)
        return None
    return value


def _cache_set(key: str, value: Any) -> None:
    if len(_QUERY_CACHE) > 250:
        now = time.time()
        for k in list(_QUERY_CACHE.keys()):
            if _QUERY_CACHE[k][0] <= now:
                _QUERY_CACHE.pop(k, None)
        if len(_QUERY_CACHE) > 250:
            _QUERY_CACHE.clear()
    _QUERY_CACHE[key] = (time.time() + _CACHE_TTL_SECONDS, value)


def is_youtube_url(text: str) -> bool:
    cleaned = (text or "").strip()
    if not cleaned or " " in cleaned:
        return False
    candidate = cleaned if cleaned.startswith(("http://", "https://")) else "https://" + cleaned
    try:
        host = (urlparse(candidate).hostname or "").lower()
        return host in ALLOWED_YOUTUBE_HOSTS
    except Exception:
        return False


def fetch_search_suggestions(query: str, limit: int = 8) -> list[str]:
    q = (query or "").strip()
    if not q or len(q) > 120:
        return []

    cache_key = f"suggest:{q.lower()}:{limit}"
    cached = _cache_get(cache_key)
    if cached is not None:
        return cached

    url = (
        "https://suggestqueries.google.com/complete/search"
        f"?client=firefox&ds=yt&hl=vi&q={urllib.parse.quote(q)}"
    )
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0"},
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="ignore"))
        suggestions = [str(s) for s in (payload[1] if len(payload) > 1 else [])][:limit]
    except Exception:
        suggestions = []

    _cache_set(cache_key, suggestions)
    return suggestions


def _innertube_search(query: str, limit: int = 6) -> list[dict[str, Any]]:
    """Ultra-fast YouTube search via Innertube JSON API (~0.3-0.6s, near-zero CPU)."""
    payload = json.dumps(
        {
            "context": {
                "client": {
                    "clientName": "WEB",
                    "clientVersion": "2.20250101.00.00",
                    "hl": "vi",
                    "gl": "VN",
                }
            },
            "query": query,
        }
    ).encode("utf-8")

    req = urllib.request.Request(
        "https://www.youtube.com/youtubei/v1/search?prettyPrint=false",
        data=payload,
        headers={
            "Content-Type": "application/json",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Origin": "https://www.youtube.com",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=8) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="ignore"))

    items: list[dict[str, Any]] = []
    seen: set[str] = set()

    def _walk(node: Any) -> None:
        if len(items) >= limit:
            return
        if isinstance(node, dict):
            vr = node.get("videoRenderer")
            if isinstance(vr, dict):
                vid = vr.get("videoId")
                if vid and vid not in seen:
                    seen.add(vid)
                    runs = (vr.get("title") or {}).get("runs") or []
                    title = "".join(r.get("text", "") for r in runs) or (vr.get("title") or {}).get("simpleText") or "YouTube Video"
                    owner_runs = (vr.get("ownerText") or {}).get("runs") or []
                    uploader = owner_runs[0].get("text", "YouTube") if owner_runs else "YouTube"
                    dur_text = (vr.get("lengthText") or {}).get("simpleText") or ""
                    # Skip livestreams (no duration text)
                    if dur_text:
                        views_text = (vr.get("viewCountText") or {}).get("simpleText") or ""
                        digits = re.sub(r"[^\d]", "", views_text)
                        view_count = int(digits) if digits else None
                        thumbs = (vr.get("thumbnail") or {}).get("thumbnails") or []
                        thumb = thumbs[-1].get("url") if thumbs else f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
                        items.append(
                            {
                                "id": vid,
                                "title": title,
                                "uploader": uploader,
                                "duration": None,
                                "duration_string": dur_text,
                                "view_count": view_count,
                                "thumbnail": thumb,
                                "webpage_url": f"https://www.youtube.com/watch?v={vid}",
                            }
                        )
                return
            for v in node.values():
                if len(items) >= limit:
                    break
                _walk(v)
        elif isinstance(node, list):
            for el in node:
                if len(items) >= limit:
                    break
                _walk(el)

    _walk(data)
    return items


def search_youtube_videos(query: str, limit: int = 8) -> list[dict[str, Any]]:
    q = (query or "").strip()
    if not q:
        return []
    limit = max(1, min(limit, 15))

    cache_key = f"search:{q.lower()}:{limit}"
    cached = _cache_get(cache_key)
    if cached is not None:
        return cached

    # Fast path: direct Innertube JSON API (~10x faster than yt-dlp search)
    try:
        fast_items = _innertube_search(q, limit=limit)
        if fast_items:
            _cache_set(cache_key, fast_items)
            return fast_items
    except Exception:
        pass

    opts = _base_ydl_opts()
    opts["extract_flat"] = "in_playlist"
    opts["skip_download"] = True

    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            result = ydl.extract_info(f"ytsearch{limit}:{q}", download=False)
    except Exception as exc:
        raise RuntimeError(friendly_error_message(exc)) from exc

    entries = (result or {}).get("entries") or []
    items: list[dict[str, Any]] = []
    for entry in entries:
        if not entry:
            continue
        vid = entry.get("id")
        if not vid:
            continue
        thumbs = entry.get("thumbnails") or []
        thumb = entry.get("thumbnail") or (
            thumbs[-1].get("url") if thumbs and isinstance(thumbs[-1], dict) else ""
        )
        if not thumb:
            thumb = f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"

        duration = entry.get("duration")
        items.append(
            {
                "id": vid,
                "title": entry.get("title") or "YouTube Video",
                "uploader": entry.get("uploader") or entry.get("channel") or "YouTube",
                "duration": duration,
                "duration_string": format_duration(duration) if duration else "",
                "view_count": entry.get("view_count"),
                "thumbnail": thumb,
                "webpage_url": f"https://www.youtube.com/watch?v={vid}",
            }
        )

    _cache_set(cache_key, items)
    return items


def detect_ffmpeg_location() -> str | None:
    system_ffmpeg = shutil.which("ffmpeg")
    if system_ffmpeg:
        return system_ffmpeg
    try:
        import imageio_ffmpeg  # type: ignore

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def validate_youtube_url(url: str) -> str:
    cleaned = (url or "").strip()
    if not cleaned:
        raise ValueError("Vui lòng nhập đường dẫn YouTube.")

    if not cleaned.startswith(("http://", "https://")):
        cleaned = "https://" + cleaned

    parsed = urlparse(cleaned)
    host = (parsed.hostname or "").lower()
    if host not in ALLOWED_YOUTUBE_HOSTS:
        raise ValueError(
            "Chỉ hỗ trợ đường dẫn YouTube hợp lệ (youtube.com, youtu.be, music.youtube.com)."
        )
    return cleaned


def sanitize_filename(name: str, fallback: str = "download") -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', " ", name or "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if not cleaned:
        return fallback
    return cleaned[:140]


def format_duration(seconds: int | float | None) -> str:
    if not seconds or seconds < 0:
        return "00:00"
    total = int(seconds)
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def friendly_error_message(exc: Exception) -> str:
    raw = str(exc)
    lower = raw.lower()
    if "sign in to confirm" in lower or "not a bot" in lower:
        return (
            "YouTube yêu cầu xác minh bot từ IP máy chủ này. "
            "Nếu đang chạy trên VPS, hãy cấu hình COOKIES_FILE (cookies.txt) "
            "hoặc PROXY_URL trong file .env."
        )
    if "http error 403" in lower:
        return (
            "YouTube từ chối truy cập luồng tải (HTTP 403). "
            "Hãy thử cập nhật yt-dlp hoặc cấu hình cookies/proxy cho server."
        )
    if "private video" in lower:
        return "Video này đang ở chế độ riêng tư (Private)."
    if "no video formats found" in lower or "requested format is not available" in lower:
        return (
            "Không lấy được định dạng tải từ YouTube (thiếu JS runtime hoặc cookies đã hết hạn). "
            "Hãy thử cập nhật cookies.txt mới hoặc redeploy server."
        )
    if "video unavailable" in lower or "this video is not available" in lower:
        return "Video không tồn tại hoặc đã bị giới hạn khu vực."
    if "live event" in lower or "is_live" in lower:
        return "Không hỗ trợ tải luồng đang phát trực tiếp (Livestream)."
    return f"Không thể xử lý video: {raw[:260]}"


def _base_ydl_opts() -> dict[str, Any]:
    cache_dir = settings.DOWNLOAD_DIR / "_ytdlp_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "nocheckcertificate": False,
        "socket_timeout": 30,
        "retries": 3,
        "http_chunk_size": 9 * 1024 * 1024,
        "cachedir": str(cache_dir),
    }
    ffmpeg_loc = detect_ffmpeg_location()
    if ffmpeg_loc:
        opts["ffmpeg_location"] = ffmpeg_loc

    cookies_path = settings.active_cookies_path
    if cookies_path:
        opts["cookiefile"] = cookies_path

    if settings.PROXY_URL:
        opts["proxy"] = settings.PROXY_URL

    return opts


def _fast_oembed_info(clean_url: str, vid: str) -> dict[str, Any] | None:
    """Instant (~150ms, 0% CPU) video metadata via YouTube oEmbed API."""
    canonical = f"https://www.youtube.com/watch?v={vid}"
    oembed_url = (
        "https://www.youtube.com/oembed"
        f"?url={urllib.parse.quote(canonical, safe='')}&format=json"
    )
    req = urllib.request.Request(
        oembed_url,
        headers={"User-Agent": "Mozilla/5.0"},
    )
    try:
        with urllib.request.urlopen(req, timeout=6) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
    except Exception:
        return None

    title = data.get("title") or "YouTube Video"
    uploader = data.get("author_name") or "YouTube"
    thumb = data.get("thumbnail_url") or f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"

    return {
        "id": vid,
        "title": title,
        "uploader": uploader,
        "duration": 0,
        "duration_string": "",
        "thumbnail": thumb,
        "view_count": None,
        "webpage_url": canonical,
        "audio_options": [
            {
                "mode": "m4a",
                "bitrate": "0",
                "label": "M4A Audio gốc",
                "badge": "Nhanh nhất • Giữ 100% chất lượng",
                "estimated_size": None,
            },
            {
                "mode": "mp3",
                "bitrate": "192",
                "label": "MP3 192 kbps",
                "badge": "Cân bằng • Phổ biến",
                "estimated_size": None,
            },
            {
                "mode": "mp3",
                "bitrate": "320",
                "label": "MP3 320 kbps",
                "badge": "Chất lượng cao",
                "estimated_size": None,
            },
            {
                "mode": "mp3",
                "bitrate": "128",
                "label": "MP3 128 kbps",
                "badge": "Nhẹ nhất",
                "estimated_size": None,
            },
        ],
        "video_options": [
            {"height": 1080, "label": "Full HD (1080p)", "ext": "mp4", "estimated_size": None},
            {"height": 720, "label": "HD (720p)", "ext": "mp4", "estimated_size": None},
            {"height": 480, "label": "SD (480p)", "ext": "mp4", "estimated_size": None},
            {"height": 360, "label": "Tiết kiệm (360p)", "ext": "mp4", "estimated_size": None},
        ],
    }


def _pre_resolve_audio_streams(vid: str, canonical_url: str) -> None:
    """Silently warm _STREAM_CACHE in background right after /api/info oEmbed returns."""
    if not _PRE_RESOLVE_SEM.acquire(blocking=False):
        return
    ev = threading.Event()
    with _PRE_RESOLVE_LOCK:
        if _stream_cache_get(canonical_url) or vid in _PRE_RESOLVE_EVENTS:
            _PRE_RESOLVE_SEM.release()
            return
        _PRE_RESOLVE_EVENTS[vid] = ev

    def _worker() -> None:
        try:
            opts = _base_ydl_opts()
            opts["skip_download"] = True
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(canonical_url, download=False)
            if not info:
                return
            best_audio_fmt = None
            best_m4a_fmt = None
            for fmt in info.get("formats") or []:
                vcodec = fmt.get("vcodec") or "none"
                acodec = fmt.get("acodec") or "none"
                proto = (fmt.get("protocol") or "").lower()
                if vcodec == "none" and acodec != "none" and fmt.get("url") and proto in ("https", "http"):
                    abr = fmt.get("abr") or fmt.get("tbr") or 0
                    if not best_audio_fmt or abr > (best_audio_fmt.get("abr") or best_audio_fmt.get("tbr") or 0):
                        best_audio_fmt = fmt
                    if (fmt.get("ext") or "").lower() == "m4a":
                        if not best_m4a_fmt or abr > (best_m4a_fmt.get("abr") or best_m4a_fmt.get("tbr") or 0):
                            best_m4a_fmt = fmt
            if best_audio_fmt or best_m4a_fmt:
                _stream_cache_set(
                    vid,
                    {
                        "title": info.get("title", "YouTube Video"),
                        "uploader": info.get("uploader") or info.get("channel") or "",
                        "best_m4a": (
                            {
                                "url": best_m4a_fmt["url"],
                                "ext": best_m4a_fmt.get("ext") or "m4a",
                                "headers": best_m4a_fmt.get("http_headers") or {},
                            }
                            if best_m4a_fmt
                            else None
                        ),
                        "best_audio": (
                            {
                                "url": best_audio_fmt["url"],
                                "ext": best_audio_fmt.get("ext") or "webm",
                                "headers": best_audio_fmt.get("http_headers") or {},
                            }
                            if best_audio_fmt
                            else None
                        ),
                    },
                )
        except Exception:
            pass
        finally:
            ev.set()
            with _PRE_RESOLVE_LOCK:
                _PRE_RESOLVE_EVENTS.pop(vid, None)
            _PRE_RESOLVE_SEM.release()
            gc.collect()

    threading.Thread(target=_worker, daemon=True, name=f"pre-{vid}").start()


def extract_video_info(url: str) -> dict[str, Any]:
    clean_url = validate_youtube_url(url)
    vid_key = _extract_video_id(clean_url)
    if vid_key:
        cached_info = _cache_get(f"info:{vid_key}")
        if cached_info is not None:
            if not _stream_cache_get(clean_url) and job_manager.active_count() == 0:
                _pre_resolve_audio_streams(vid_key, cached_info["webpage_url"])
            return cached_info

        # Ultra-fast instant metadata (~150ms) so pasting links on mobile feels instant
        fast_info = _fast_oembed_info(clean_url, vid_key)
        if fast_info is not None:
            _cache_set(f"info:{vid_key}", fast_info)
            if job_manager.active_count() == 0:
                _pre_resolve_audio_streams(vid_key, fast_info["webpage_url"])
            return fast_info

    opts = _base_ydl_opts()
    opts["skip_download"] = True

    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(clean_url, download=False)
    except Exception as exc:
        raise RuntimeError(friendly_error_message(exc)) from exc

    if not info:
        raise RuntimeError("Không lấy được thông tin từ đường dẫn này.")

    if info.get("is_live"):
        raise RuntimeError("Không hỗ trợ tải video đang phát trực tiếp (Livestream).")

    duration = info.get("duration") or 0
    if settings.MAX_DURATION_SECONDS > 0 and duration > settings.MAX_DURATION_SECONDS:
        max_mins = settings.MAX_DURATION_SECONDS // 60
        raise RuntimeError(
            f"Video dài hơn giới hạn cho phép của server ({max_mins} phút)."
        )

    formats = info.get("formats") or []

    # Collect available video heights and estimate file sizes
    best_audio_size = 0
    best_audio_fmt: dict[str, Any] | None = None
    best_m4a_fmt: dict[str, Any] | None = None
    height_sizes: dict[int, int] = {}
    for fmt in formats:
        vcodec = fmt.get("vcodec") or "none"
        acodec = fmt.get("acodec") or "none"
        fsize = fmt.get("filesize") or fmt.get("filesize_approx") or 0
        if vcodec == "none" and acodec != "none":
            if fsize > best_audio_size:
                best_audio_size = int(fsize)
            proto = (fmt.get("protocol") or "").lower()
            if fmt.get("url") and proto in ("https", "http"):
                abr = fmt.get("abr") or fmt.get("tbr") or 0
                if not best_audio_fmt or abr > (best_audio_fmt.get("abr") or best_audio_fmt.get("tbr") or 0):
                    best_audio_fmt = fmt
                if (fmt.get("ext") or "").lower() == "m4a":
                    if not best_m4a_fmt or abr > (best_m4a_fmt.get("abr") or best_m4a_fmt.get("tbr") or 0):
                        best_m4a_fmt = fmt
        elif vcodec != "none":
            h = fmt.get("height")
            if isinstance(h, int) and h >= 240:
                if h not in height_sizes or fsize > height_sizes[h]:
                    height_sizes[h] = int(fsize)

    vid = info.get("id", "")
    if vid and (best_audio_fmt or best_m4a_fmt):
        _stream_cache_set(
            vid,
            {
                "title": info.get("title", "YouTube Video"),
                "uploader": info.get("uploader") or info.get("channel") or "",
                "best_m4a": (
                    {
                        "url": best_m4a_fmt["url"],
                        "ext": best_m4a_fmt.get("ext") or "m4a",
                        "headers": best_m4a_fmt.get("http_headers") or {},
                    }
                    if best_m4a_fmt
                    else None
                ),
                "best_audio": (
                    {
                        "url": best_audio_fmt["url"],
                        "ext": best_audio_fmt.get("ext") or "webm",
                        "headers": best_audio_fmt.get("http_headers") or {},
                    }
                    if best_audio_fmt
                    else None
                ),
            },
        )

    standard_heights = [2160, 1440, 1080, 720, 480, 360]
    available_heights = sorted(height_sizes.keys(), reverse=True)
    video_options: list[dict[str, Any]] = []
    for target in standard_heights:
        matching = [h for h in available_heights if h >= target]
        if not matching:
            continue
        exact_or_closest = target if target in height_sizes else min(matching)
        est_bytes = height_sizes.get(exact_or_closest, 0) + best_audio_size
        label_map = {
            2160: "4K (2160p)",
            1440: "2K (1440p)",
            1080: "Full HD (1080p)",
            720: "HD (720p)",
            480: "SD (480p)",
            360: "Tiết kiệm (360p)",
        }
        video_options.append(
            {
                "height": target,
                "label": label_map.get(target, f"{target}p"),
                "ext": "mp4",
                "estimated_size": est_bytes if est_bytes > 0 else None,
            }
        )

    if not video_options:
        video_options.append(
            {
                "height": 720,
                "label": "Tự động tốt nhất (MP4)",
                "ext": "mp4",
                "estimated_size": None,
            }
        )

    audio_options = [
        {
            "mode": "mp3",
            "bitrate": "320",
            "label": "MP3 320 kbps",
            "badge": "Phổ biến nhất",
            "estimated_size": int(duration * 320 * 1000 / 8) if duration else None,
        },
        {
            "mode": "mp3",
            "bitrate": "192",
            "label": "MP3 192 kbps",
            "badge": "Cân bằng",
            "estimated_size": int(duration * 192 * 1000 / 8) if duration else None,
        },
        {
            "mode": "mp3",
            "bitrate": "128",
            "label": "MP3 128 kbps",
            "badge": "Nhẹ nhất",
            "estimated_size": int(duration * 128 * 1000 / 8) if duration else None,
        },
        {
            "mode": "m4a",
            "bitrate": "0",
            "label": "M4A Audio gốc",
            "badge": "Không nén lại • Nhanh nhất",
            "estimated_size": best_audio_size if best_audio_size > 0 else None,
        },
    ]

    result_payload = {
        "id": info.get("id", ""),
        "title": info.get("title", "YouTube Video"),
        "uploader": info.get("uploader") or info.get("channel") or "YouTube",
        "duration": duration,
        "duration_string": format_duration(duration),
        "thumbnail": info.get("thumbnail") or "",
        "view_count": info.get("view_count"),
        "webpage_url": info.get("webpage_url") or clean_url,
        "audio_options": audio_options,
        "video_options": video_options,
    }
    if result_payload["id"]:
        _cache_set(f"info:{result_payload['id']}", result_payload)
    return result_payload


@dataclass
class DownloadJob:
    job_id: str
    url: str
    mode: str  # "mp3" | "m4a" | "mp4"
    bitrate: str = "192"
    height: int = 720
    status: str = "queued"  # queued | downloading | converting | ready | error
    progress: float = 0.0
    speed: str = ""
    eta: str = ""
    message: str = "Đang chờ xử lý..."
    title: str = ""
    download_filename: str = ""
    file_path: str | None = None
    file_size: int = 0
    error: str | None = None
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "mode": self.mode,
            "bitrate": self.bitrate,
            "height": self.height,
            "status": self.status,
            "progress": round(self.progress, 1),
            "speed": self.speed,
            "eta": self.eta,
            "message": self.message,
            "title": self.title,
            "download_filename": self.download_filename,
            "file_size": self.file_size,
            "error": self.error,
            "download_url": (
                f"/api/jobs/{self.job_id}/file" if self.status == "ready" else None
            ),
        }


class JobManager:
    def __init__(self) -> None:
        self.jobs: dict[str, DownloadJob] = {}
        self.executor = ThreadPoolExecutor(
            max_workers=settings.MAX_CONCURRENT_JOBS,
            thread_name_prefix="yt-worker",
        )

    def active_count(self) -> int:
        return sum(
            1
            for j in self.jobs.values()
            if j.status in ("queued", "downloading", "converting")
        )

    def create_job(
        self,
        url: str,
        mode: str,
        bitrate: str = "192",
        height: int = 720,
    ) -> DownloadJob:
        clean_url = validate_youtube_url(url)
        mode = mode.lower().strip()
        if mode not in {"mp3", "m4a", "mp4"}:
            raise ValueError("Định dạng không hợp lệ. Chỉ hỗ trợ mp3, m4a, mp4.")

        if mode == "mp3" and bitrate not in VALID_AUDIO_BITRATES:
            bitrate = "192"

        if mode == "mp4" and height not in VALID_VIDEO_HEIGHTS:
            height = 720

        if not detect_ffmpeg_location():
            raise RuntimeError(
                "Server chưa có FFmpeg nên không thể chuyển đổi MP3/MP4."
            )

        job_id = uuid.uuid4().hex[:12]
        job = DownloadJob(
            job_id=job_id,
            url=clean_url,
            mode=mode,
            bitrate=bitrate,
            height=height,
        )
        self.jobs[job_id] = job
        self.executor.submit(self._run_job, job)
        return job

    def get_job(self, job_id: str) -> DownloadJob | None:
        return self.jobs.get(job_id)

    def _download_direct_stream(
        self,
        job: DownloadJob,
        stream_info: dict[str, Any],
        dest_path: Path,
        max_pct: float,
    ) -> None:
        """Download via 9MB HTTP Range chunks to bypass Google CDN ~30KB/s non-range throttling."""
        base_headers = {"User-Agent": "Mozilla/5.0"}
        base_headers.update(stream_info.get("headers") or {})
        chunk_window = 9 * 1024 * 1024  # 9 MB per Range request (stays under YouTube 10MB throttle cap)
        started = time.time()
        downloaded = 0
        total = 0

        with dest_path.open("wb") as out:
            while True:
                req_headers = dict(base_headers)
                end_byte = downloaded + chunk_window - 1
                if total > 0:
                    end_byte = min(end_byte, total - 1)
                req_headers["Range"] = f"bytes={downloaded}-{end_byte}"

                req = urllib.request.Request(stream_info["url"], headers=req_headers)
                with urllib.request.urlopen(req, timeout=45) as resp:
                    status_code = getattr(resp, "status", 200)
                    content_range = resp.headers.get("Content-Range") or ""
                    if "/" in content_range:
                        try:
                            total = int(content_range.rsplit("/", 1)[1])
                        except ValueError:
                            pass
                    elif total == 0:
                        try:
                            total = int(resp.headers.get("Content-Length") or 0)
                        except ValueError:
                            total = 0

                    got_this_chunk = 0
                    while True:
                        buf = resp.read(131072)
                        if not buf:
                            break
                        out.write(buf)
                        got_this_chunk += len(buf)
                        downloaded += len(buf)
                        elapsed = max(0.05, time.time() - started)
                        bps = downloaded / elapsed
                        if total > 0:
                            job.progress = min(max_pct, (downloaded / total) * max_pct)
                        job.speed = (
                            f"{bps / (1024 * 1024):.1f} MB/s"
                            if bps >= 1024 * 1024
                            else f"{bps / 1024:.0f} KB/s"
                        )
                        job.updated_at = time.time()

                    # Stop if server returned full body (200), empty chunk, or we reached total
                    if status_code == 200 or got_this_chunk == 0:
                        break
                    if total > 0 and downloaded >= total:
                        break
                    if got_this_chunk < chunk_window:
                        break

    def _try_fast_audio_path(self, job: DownloadJob, job_dir: Path) -> bool:
        """Fast path using cached direct stream URL from /api/info or waiting for in-flight pre-resolve."""
        if job.mode not in ("m4a", "mp3"):
            return False

        cached = _stream_cache_get(job.url)
        if not cached:
            vid = _extract_video_id(job.url)
            if vid:
                with _PRE_RESOLVE_LOCK:
                    in_flight = _PRE_RESOLVE_EVENTS.get(vid)
                if in_flight is not None:
                    job.status = "downloading"
                    job.message = "Đang hoàn tất giải mã luồng âm thanh..."
                    job.updated_at = time.time()
                    in_flight.wait(timeout=35)
                    cached = _stream_cache_get(job.url)

        if not cached:
            return False

        stream = cached.get("best_m4a") if job.mode == "m4a" else (cached.get("best_audio") or cached.get("best_m4a"))
        if not stream or not stream.get("url"):
            return False

        try:
            job.status = "downloading"
            job.message = "Đang tải trực tiếp luồng âm thanh (chế độ tăng tốc)..."
            job.updated_at = time.time()

            raw_ext = stream.get("ext") or "m4a"
            raw_path = job_dir / f"raw.{raw_ext}"
            self._download_direct_stream(
                job,
                stream,
                raw_path,
                max_pct=96.0 if job.mode == "m4a" else 80.0,
            )

            title = cached.get("title") or f"youtube_{job.job_id}"
            uploader = cached.get("uploader") or ""
            job.title = title
            safe_title = sanitize_filename(title, fallback=f"youtube_{job.job_id}")

            if job.mode == "m4a" and raw_ext.lower() == "m4a":
                final_file = job_dir / "media.m4a"
                raw_path.rename(final_file)
            else:
                ffmpeg_exe = detect_ffmpeg_location()
                if not ffmpeg_exe:
                    return False
                job.status = "converting"
                job.progress = 85.0
                job.speed = ""
                job.eta = ""
                job.message = "Đang chuyển mã sang MP3 bằng FFmpeg..."
                job.updated_at = time.time()

                final_ext = ".mp3" if job.mode == "mp3" else ".m4a"
                final_file = job_dir / f"media{final_ext}"
                cmd = [ffmpeg_exe, "-y", "-i", str(raw_path), "-vn", "-threads", "1"]
                if job.mode == "mp3":
                    cmd += ["-c:a", "libmp3lame", "-b:a", f"{job.bitrate}k", "-compression_level", "9"]
                else:
                    cmd += ["-c:a", "aac", "-b:a", "192k"]
                if title:
                    cmd += ["-metadata", f"title={title}"]
                if uploader:
                    cmd += ["-metadata", f"artist={uploader}"]
                cmd.append(str(final_file))

                proc = subprocess.run(cmd, capture_output=True, timeout=300)
                raw_path.unlink(missing_ok=True)
                if proc.returncode != 0 or not final_file.is_file():
                    return False

            job.download_filename = f"{safe_title}{final_file.suffix.lower()}"
            job.file_path = str(final_file)
            job.file_size = final_file.stat().st_size
            job.progress = 100.0
            job.status = "ready"
            job.speed = ""
            job.eta = ""
            job.message = "Hoàn tất! Sẵn sàng tải về máy."
            job.updated_at = time.time()
            return True
        except Exception:
            for p in job_dir.iterdir():
                if p.is_file():
                    p.unlink(missing_ok=True)
            return False

    def _run_job(self, job: DownloadJob) -> None:
        job_dir = settings.DOWNLOAD_DIR / job.job_id
        job_dir.mkdir(parents=True, exist_ok=True)

        # Try ultra-fast cached direct download first (saves ~15s on Render Free CPU)
        if self._try_fast_audio_path(job, job_dir):
            gc.collect()
            return

        def _format_speed(bps: float | None) -> str:
            if not bps or bps <= 0:
                return ""
            if bps >= 1024 * 1024:
                return f"{bps / (1024 * 1024):.1f} MB/s"
            return f"{bps / 1024:.0f} KB/s"

        def progress_hook(d: dict[str, Any]) -> None:
            status = d.get("status")
            if status == "downloading":
                job.status = "downloading"
                total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                downloaded = d.get("downloaded_bytes") or 0
                if total > 0:
                    # Reserve 85% for downloading, 15% for FFmpeg converting/merging
                    pct = min(85.0, (downloaded / total) * 85.0)
                    job.progress = max(job.progress, pct)
                job.speed = _format_speed(d.get("speed"))
                eta = d.get("eta")
                job.eta = f"{int(eta)}s" if isinstance(eta, (int, float)) else ""
                job.message = "Đang tải luồng dữ liệu từ YouTube..."
                job.updated_at = time.time()
            elif status == "finished":
                job.status = "converting"
                job.progress = max(job.progress, 88.0)
                job.speed = ""
                job.eta = ""
                job.message = (
                    "Đang chuyển mã sang MP3 bằng FFmpeg..."
                    if job.mode == "mp3"
                    else "Đang đóng gói file hoàn chỉnh..."
                )
                job.updated_at = time.time()

        def postprocessor_hook(d: dict[str, Any]) -> None:
            if d.get("status") == "started":
                job.status = "converting"
                job.progress = max(job.progress, 92.0)
                job.message = "Đang xử lý âm thanh & gắn metadata..."
                job.updated_at = time.time()
            elif d.get("status") == "finished":
                job.progress = max(job.progress, 98.0)
                job.updated_at = time.time()

        opts = _base_ydl_opts()
        opts["outtmpl"] = str(job_dir / "media.%(ext)s")
        opts["progress_hooks"] = [progress_hook]
        opts["postprocessor_hooks"] = [postprocessor_hook]
        opts["postprocessor_args"] = (
            {"ffmpeg": ["-threads", "1", "-compression_level", "9"]}
            if job.mode == "mp3"
            else {"ffmpeg": ["-threads", "1"]}
        )

        if job.mode == "mp3":
            opts["format"] = "bestaudio/best"
            opts["postprocessors"] = [
                {
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "mp3",
                    "preferredquality": job.bitrate,
                },
            ]
            expected_ext = ".mp3"
        elif job.mode == "m4a":
            opts["format"] = "bestaudio[ext=m4a]/bestaudio/best"
            opts["postprocessors"] = []
            expected_ext = ".m4a"
        else:
            h = job.height
            opts["format"] = (
                f"bestvideo[height<={h}][ext=mp4]+bestaudio[ext=m4a]/"
                f"bestvideo[height<={h}]+bestaudio/"
                f"best[height<={h}]/best"
            )
            opts["merge_output_format"] = "mp4"
            opts["postprocessors"] = [{"key": "FFmpegMetadata"}]
            expected_ext = ".mp4"

        try:
            job.status = "downloading"
            job.message = "Đang kết nối tới YouTube..."
            job.updated_at = time.time()

            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(job.url, download=True)

            title = (info or {}).get("title") or f"youtube_{job.job_id}"
            job.title = title

            # Find final output file in job_dir
            candidates = [
                p
                for p in job_dir.iterdir()
                if p.is_file() and not p.name.endswith(".part")
            ]
            final_file = next(
                (p for p in candidates if p.suffix.lower() == expected_ext),
                candidates[0] if candidates else None,
            )
            if not final_file or not final_file.exists():
                raise RuntimeError("Không tìm thấy file thành phẩm sau khi chuyển đổi.")

            safe_title = sanitize_filename(title, fallback=f"youtube_{job.job_id}")
            job.download_filename = f"{safe_title}{final_file.suffix.lower()}"
            job.file_path = str(final_file)
            job.file_size = final_file.stat().st_size
            job.progress = 100.0
            job.status = "ready"
            job.speed = ""
            job.eta = ""
            job.message = "Hoàn tất! Sẵn sàng tải về máy."
            job.updated_at = time.time()

        except Exception as exc:
            job.status = "error"
            job.error = friendly_error_message(exc)
            job.message = job.error
            job.updated_at = time.time()
            shutil.rmtree(job_dir, ignore_errors=True)
        finally:
            gc.collect()

    def cleanup_expired(self) -> int:
        cutoff = time.time() - (settings.FILE_TTL_MINUTES * 60)
        removed = 0
        for job_id in list(self.jobs.keys()):
            job = self.jobs[job_id]
            if job.status in ("ready", "error") and job.updated_at < cutoff:
                job_dir = settings.DOWNLOAD_DIR / job_id
                shutil.rmtree(job_dir, ignore_errors=True)
                self.jobs.pop(job_id, None)
                removed += 1

        # Also sweep orphan folders left from previous restarts (keep _ytdlp_cache)
        if settings.DOWNLOAD_DIR.exists():
            for child in settings.DOWNLOAD_DIR.iterdir():
                if child.is_dir() and child.name not in self.jobs and not child.name.startswith("_"):
                    try:
                        if child.stat().st_mtime < cutoff:
                            shutil.rmtree(child, ignore_errors=True)
                    except OSError:
                        pass
        return removed


job_manager = JobManager()


async def run_extract_info(url: str) -> dict[str, Any]:
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, extract_video_info, url)


async def run_suggest(query: str, limit: int = 8) -> list[str]:
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, fetch_search_suggestions, query, limit)


async def run_search(query: str, limit: int = 8) -> list[dict[str, Any]]:
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, search_youtube_videos, query, limit)
