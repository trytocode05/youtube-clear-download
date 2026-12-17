import base64
import hashlib
import os
import re
import shutil
import threading
import time
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

_COOKIE_LOCK = threading.Lock()
_LAST_COOKIE_FINGERPRINT: str | None = None
_LAST_COOKIE_SOURCE: str | None = None
_PROXY_LOCK = threading.Lock()
_PROXY_INDEX = 0

_AUTH_COOKIE_NAMES = {
    "SAPISID",
    "__Secure-3PAPISID",
    "__Secure-1PAPISID",
    "LOGIN_INFO",
    "SID",
    "__Secure-1PSID",
    "__Secure-3PSID",
}


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


def _normalize_cookies_text(raw: str) -> str:
    """Normalize raw/base64/escaped cookies.txt content into valid Netscape format."""
    text = (raw or "").strip()
    if not text:
        return ""

    # Auto-decode base64-encoded cookies.txt (safe way to store cookies in Render Env Vars)
    if "\t" not in text and "youtube.com" not in text.lower():
        compact = re.sub(r"\s+", "", text)
        if len(compact) >= 40 and re.fullmatch(r"[A-Za-z0-9+/=_-]+", compact):
            try:
                padded = compact + "=" * (-len(compact) % 4)
                decoded = base64.b64decode(padded).decode("utf-8", errors="ignore")
                if "youtube.com" in decoded.lower() or "netscape" in decoded.lower():
                    text = decoded.strip()
            except Exception:
                pass

    # Handle literal \r\n, \n, \t escapes from single-line env vars
    if "\\n" in text and "\n" not in text:
        text = text.replace("\\r\\n", "\n").replace("\\n", "\n")
    if "\\t" in text and "\t" not in text:
        text = text.replace("\\t", "\t")

    text = text.replace("\r\n", "\n").replace("\r", "\n")

    # Ensure Netscape header exists so MozillaCookieJar / yt-dlp accepts it
    first_non_empty = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
    if not first_non_empty.startswith("# Netscape HTTP Cookie File") and not first_non_empty.startswith("# HTTP Cookie File"):
        text = "# Netscape HTTP Cookie File\n" + text

    return text.rstrip("\n") + "\n"


def _atomic_write_text(dest: Path, content: str) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f"{dest.name}.{os.getpid()}.tmp")
    tmp.write_text(content, encoding="utf-8")
    os.replace(tmp, dest)


def _inspect_cookie_file(path: Path) -> dict[str, Any]:
    """Parse a Netscape cookie file (without exposing secrets) for health diagnostics."""
    now = time.time()
    total_lines = 0
    yt_lines = 0
    auth_found = 0
    auth_unexpired = 0
    bad_lines = 0

    try:
        raw_lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return {
            "total_lines": 0,
            "yt_lines": 0,
            "has_auth_cookies": False,
            "auth_expired": False,
            "valid": False,
            "warning": "Không đọc được file cookies.",
        }

    for line in raw_lines:
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#") and not stripped.startswith("#HttpOnly_"):
            continue
        parts = stripped.split("\t")
        if len(parts) < 7:
            bad_lines += 1
            continue
        total_lines += 1
        domain = parts[0].lower()
        expiry_str = parts[4].strip()
        name = parts[5].strip()
        if "youtube.com" in domain or "google.com" in domain:
            yt_lines += 1
            if name in _AUTH_COOKIE_NAMES:
                auth_found += 1
                try:
                    exp = int(float(expiry_str))
                except ValueError:
                    exp = 0
                if exp == 0 or exp > now:
                    auth_unexpired += 1

    has_auth = auth_found > 0
    auth_expired = has_auth and auth_unexpired == 0
    warning: str | None = None
    if total_lines == 0:
        warning = (
            "File cookies sai định dạng Netscape (thiếu ký tự Tab giữa 7 cột). "
            "Hãy upload Secret File /etc/secrets/cookies.txt hoặc mã hóa Base64 cho COOKIES_CONTENT."
        )
    elif yt_lines == 0:
        warning = "File cookies không chứa cookie của youtube.com."
    elif not has_auth:
        warning = "File cookies thiếu phiên đăng nhập YouTube (SAPISID/LOGIN_INFO). Hãy đăng nhập trước khi export."
    elif auth_expired:
        warning = "Cookies đăng nhập YouTube đã hết hạn. Hãy export lại từ cửa sổ Ẩn danh (Incognito)."

    valid = total_lines > 0 and yt_lines > 0 and has_auth and not auth_expired
    return {
        "total_lines": total_lines,
        "yt_lines": yt_lines,
        "bad_lines": bad_lines,
        "has_auth_cookies": has_auth,
        "auth_expired": auth_expired,
        "valid": valid,
        "warning": warning,
    }


class Settings:
    APP_NAME: str = os.getenv("APP_NAME", "CleanTube")
    HOST: str = os.getenv("HOST", "0.0.0.0")
    PORT: int = _int_env("PORT", 8000)

    DOWNLOAD_DIR: Path = Path(
        os.getenv("DOWNLOAD_DIR", str(BASE_DIR / "tmp_downloads"))
    ).resolve()

    # Optional: path to Netscape-format cookies.txt (strongly recommended on VPS)
    COOKIES_FILE: str = os.getenv("COOKIES_FILE", "").strip()

    # Optional: raw or base64-encoded cookies.txt content via Secret/Env
    COOKIES_CONTENT: str = os.getenv("COOKIES_CONTENT", "").strip()

    # Optional: HTTP / SOCKS5 proxy URL (supports comma-separated list for round-robin rotation)
    PROXY_URL: str = os.getenv("PROXY_URL", "").strip()

    # Optional: bgutil-ytdlp-pot-provider HTTP server URL (e.g., http://127.0.0.1:4416)
    POT_PROVIDER_URL: str = os.getenv("POT_PROVIDER_URL", "").strip()

    # Optional: override yt-dlp youtube player_client list (comma-separated)
    YTDLP_PLAYER_CLIENTS: str = os.getenv("YTDLP_PLAYER_CLIENTS", "").strip()

    # Optional: simple shared secret to protect a public VPS instance
    API_ACCESS_KEY: str = os.getenv("API_ACCESS_KEY", "").strip()

    # Resource & performance tuning
    MAX_CONCURRENT_JOBS: int = max(1, _int_env("MAX_CONCURRENT_JOBS", 3))
    CONCURRENT_FRAGMENTS: int = max(1, min(8, _int_env("CONCURRENT_FRAGMENTS", 4)))
    # 0 = auto (uses 1 on single-core/Render Free, all cores on multi-core VPS/HF Spaces)
    FFMPEG_THREADS: int = max(0, min(8, _int_env("FFMPEG_THREADS", 0)))
    FILE_TTL_MINUTES: int = max(5, _int_env("FILE_TTL_MINUTES", 30))
    MAX_DURATION_SECONDS: int = max(0, _int_env("MAX_DURATION_SECONDS", 7200))

    @property
    def proxy_list(self) -> list[str]:
        return [p.strip() for p in self.PROXY_URL.split(",") if p.strip()]

    def next_proxy(self) -> str | None:
        global _PROXY_INDEX
        proxies = self.proxy_list
        if not proxies:
            return None
        if len(proxies) == 1:
            return proxies[0]
        with _PROXY_LOCK:
            chosen = proxies[_PROXY_INDEX % len(proxies)]
            _PROXY_INDEX += 1
            return chosen

    @property
    def effective_ffmpeg_threads(self) -> str:
        if self.FFMPEG_THREADS > 0:
            return str(self.FFMPEG_THREADS)
        # Render Free exposes multi-core host cpu_count but throttles to 0.1 vCPU
        if os.getenv("RENDER") == "true" and self.MAX_CONCURRENT_JOBS <= 1:
            return "1"
        cores = os.cpu_count() or 1
        return "1" if cores <= 1 else "0"

    CORS_ORIGINS: list[str] = [
        o.strip()
        for o in os.getenv("CORS_ORIGINS", "*").split(",")
        if o.strip()
    ]

    def _resolve_cookies_internal(self) -> tuple[Path | None, str | None]:
        global _LAST_COOKIE_FINGERPRINT, _LAST_COOKIE_SOURCE
        runtime_cookie = self.DOWNLOAD_DIR / "_runtime_cookies.txt"

        with _COOKIE_LOCK:
            # 1. Prefer Render Secret Files / explicit COOKIES_FILE over env string if both exist?
            # Keep backward compatibility: check COOKIES_CONTENT first, then COOKIES_FILE, then /etc/secrets, then local.
            if self.COOKIES_CONTENT:
                normalized = _normalize_cookies_text(self.COOKIES_CONTENT)
                if normalized:
                    fp = "env:" + hashlib.sha256(normalized.encode("utf-8")).hexdigest()
                    if (
                        fp != _LAST_COOKIE_FINGERPRINT
                        or not runtime_cookie.is_file()
                        or runtime_cookie.stat().st_size == 0
                    ):
                        _atomic_write_text(runtime_cookie, normalized)
                        _LAST_COOKIE_FINGERPRINT = fp
                    _LAST_COOKIE_SOURCE = "COOKIES_CONTENT"
                    return runtime_cookie, "COOKIES_CONTENT"

            candidates: list[tuple[Path, str]] = []
            if self.COOKIES_FILE:
                p = Path(self.COOKIES_FILE)
                resolved = p if p.is_absolute() else (BASE_DIR / p).resolve()
                candidates.append((resolved, "COOKIES_FILE"))

            # Auto-detect Render Secret Files (/etc/secrets/cookies.txt or *cookie*)
            render_secrets = Path("/etc/secrets")
            if render_secrets.is_dir():
                candidates.append((render_secrets / "cookies.txt", "/etc/secrets/cookies.txt"))
                for f in sorted(render_secrets.glob("*cookie*")):
                    if f.is_file() and f.name != "cookies.txt":
                        candidates.append((f, str(f)))

            # Also check local ./cookies/cookies.txt
            candidates.append((BASE_DIR / "cookies" / "cookies.txt", "cookies/cookies.txt"))

            for path, source_label in candidates:
                try:
                    if path.is_file() and path.stat().st_size > 0:
                        st = path.stat()
                        fp = f"file:{path}:{st.st_mtime_ns}:{st.st_size}"
                        if (
                            fp != _LAST_COOKIE_FINGERPRINT
                            or not runtime_cookie.is_file()
                            or runtime_cookie.stat().st_size == 0
                        ):
                            raw = path.read_text(encoding="utf-8", errors="ignore")
                            normalized = _normalize_cookies_text(raw)
                            if normalized:
                                _atomic_write_text(runtime_cookie, normalized)
                            else:
                                shutil.copyfile(path, runtime_cookie)
                            _LAST_COOKIE_FINGERPRINT = fp
                        _LAST_COOKIE_SOURCE = source_label
                        return runtime_cookie, source_label
                except OSError:
                    continue

            return None, None

    @property
    def active_cookies_path(self) -> str | None:
        path, _ = self._resolve_cookies_internal()
        return str(path) if path else None

    def cookies_diagnostics(self) -> dict[str, Any]:
        path, source = self._resolve_cookies_internal()
        if not path:
            return {
                "configured": False,
                "valid": False,
                "source": None,
                "total_lines": 0,
                "has_auth_cookies": False,
                "auth_expired": False,
                "warning": None,
            }
        info = _inspect_cookie_file(path)
        return {
            "configured": True,
            "source": source,
            **info,
        }


settings = Settings()
settings.DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
