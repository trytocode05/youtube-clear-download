import os
import shutil
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


class Settings:
    APP_NAME: str = os.getenv("APP_NAME", "CleanTube")
    HOST: str = os.getenv("HOST", "0.0.0.0")
    PORT: int = _int_env("PORT", 8000)

    DOWNLOAD_DIR: Path = Path(
        os.getenv("DOWNLOAD_DIR", str(BASE_DIR / "tmp_downloads"))
    ).resolve()

    # Optional: path to Netscape-format cookies.txt (strongly recommended on VPS)
    COOKIES_FILE: str = os.getenv("COOKIES_FILE", "").strip()

    # Optional: raw cookies.txt content via Secret/Env (ideal for Render / HF Spaces)
    COOKIES_CONTENT: str = os.getenv("COOKIES_CONTENT", "").strip()

    # Optional: HTTP / SOCKS5 proxy URL (e.g., socks5://user:pass@host:port)
    PROXY_URL: str = os.getenv("PROXY_URL", "").strip()

    # Optional: simple shared secret to protect a public VPS instance
    API_ACCESS_KEY: str = os.getenv("API_ACCESS_KEY", "").strip()

    # Resource & abuse protection for VPS
    MAX_CONCURRENT_JOBS: int = max(1, _int_env("MAX_CONCURRENT_JOBS", 3))
    FILE_TTL_MINUTES: int = max(5, _int_env("FILE_TTL_MINUTES", 30))
    MAX_DURATION_SECONDS: int = max(0, _int_env("MAX_DURATION_SECONDS", 7200))

    CORS_ORIGINS: list[str] = [
        o.strip()
        for o in os.getenv("CORS_ORIGINS", "*").split(",")
        if o.strip()
    ]

    @property
    def active_cookies_path(self) -> str | None:
        runtime_cookie = self.DOWNLOAD_DIR / "_runtime_cookies.txt"

        if self.COOKIES_CONTENT:
            content = self.COOKIES_CONTENT
            if "\\n" in content and "\n" not in content:
                content = content.replace("\\n", "\n")
            runtime_cookie.write_text(content, encoding="utf-8")
            return str(runtime_cookie)

        candidates: list[Path] = []
        if self.COOKIES_FILE:
            p = Path(self.COOKIES_FILE)
            candidates.append(p if p.is_absolute() else (BASE_DIR / p).resolve())

        # Auto-detect Render Secret Files (/etc/secrets/cookies.txt or *cookie*)
        render_secrets = Path("/etc/secrets")
        if render_secrets.is_dir():
            candidates.append(render_secrets / "cookies.txt")
            for f in sorted(render_secrets.glob("*cookie*")):
                if f.is_file():
                    candidates.append(f)

        # Also check local ./cookies/cookies.txt
        candidates.append(BASE_DIR / "cookies" / "cookies.txt")

        for path in candidates:
            try:
                if path.is_file() and path.stat().st_size > 0:
                    need_copy = (
                        not runtime_cookie.is_file()
                        or runtime_cookie.stat().st_size == 0
                        or path.stat().st_mtime > runtime_cookie.stat().st_mtime
                    )
                    if need_copy:
                        shutil.copyfile(path, runtime_cookie)
                    return str(runtime_cookie)
            except OSError:
                continue
        return None


settings = Settings()
settings.DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
