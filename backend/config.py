from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _load_environment_files(root: Path) -> None:
    """Load project env files without overriding variables supplied by the parent process."""
    protected = set(os.environ)
    loaded: dict[str, str] = {}
    for path in (root / ".env", root / "backend" / ".env"):
        if not path.is_file():
            continue
        for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.removeprefix("export ").strip()
            if not key or not key.replace("_", "a").isalnum() or key[0].isdigit() or key in protected:
                continue
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
                value = value[1:-1]
            loaded[key] = value
    os.environ.update(loaded)


@dataclass(frozen=True)
class Settings:
    database_path: Path
    provider_mode: str
    cors_origins: tuple[str, ...]
    export_root: Path
    openai_base_url: str = "https://api.openai.com/v1"
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    search_provider: str | None = "searxng"
    searxng_base_url: str = "http://localhost:8080"
    searxng_version: str = "unknown"
    searxng_language: str = "en"
    searxng_safesearch: int = 0
    searxng_engines: tuple[str, ...] = ()
    searxng_timeout_seconds: float = 10
    user_agent: str = "HarnessShift/3.0 (+research; read-only)"
    max_search_results: int = 5
    max_pages_per_run: int = 3
    max_chars_per_page: int = 12000
    web_timeout_seconds: float = 15
    web_max_response_bytes: int = 2_000_000

    @classmethod
    def from_env(cls) -> Settings:
        default_root = Path(__file__).resolve().parents[1]
        _load_environment_files(Path(os.getenv("HARNESSHIFT_ROOT", default_root)))
        root = Path(os.getenv("HARNESSHIFT_ROOT", default_root))
        mode = os.getenv("HARNESSHIFT_PROVIDER_MODE", "disabled").lower()
        if mode not in {"disabled", "mock", "live"}:
            raise ValueError("HARNESSHIFT_PROVIDER_MODE must be disabled, mock, or live")
        settings = cls(
            database_path=Path(
                os.getenv("HARNESS_DB_PATH", os.getenv("HARNESSHIFT_DATABASE", str(root / "backend" / "data" / "v3.sqlite3")))
            ),
            provider_mode=mode,
            cors_origins=tuple(
                value.strip()
                for value in os.getenv("HARNESSHIFT_CORS", "http://localhost:5173").split(",")
                if value.strip()
            ),
            export_root=Path(os.getenv("HARNESSHIFT_EXPORT_ROOT", str(root / "exports"))),
            openai_base_url=os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1"),
            openrouter_base_url=os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1"),
            search_provider=os.getenv("SEARCH_PROVIDER", "searxng").strip().lower() or None,
            searxng_base_url=os.getenv("SEARXNG_BASE_URL", "http://localhost:8080").strip(),
            searxng_version=os.getenv("SEARXNG_VERSION", "").strip() or "unknown",
            searxng_language=os.getenv("SEARXNG_LANGUAGE", "en").strip() or "en",
            searxng_safesearch=int(os.getenv("SEARXNG_SAFESEARCH", "0")),
            searxng_engines=tuple(item.strip() for item in os.getenv("SEARXNG_ENGINES", "").split(",") if item.strip()),
            searxng_timeout_seconds=float(os.getenv("SEARXNG_TIMEOUT_SECONDS", "10")),
            user_agent=os.getenv("USER_AGENT", "HarnessShift/3.0 (+research; read-only)"),
            max_search_results=int(os.getenv("SEARXNG_MAX_RESULTS", "5")),
            max_pages_per_run=int(os.getenv("MAX_PAGES_PER_RUN", "3")),
            max_chars_per_page=int(os.getenv("MAX_CHARS_PER_PAGE", "12000")),
            web_timeout_seconds=float(os.getenv("WEB_TIMEOUT_SECONDS", "15")),
            web_max_response_bytes=int(os.getenv("WEB_MAX_RESPONSE_BYTES", "2000000")),
        )
        settings.validate_search()
        return settings

    def validate_search(self) -> None:
        if self.search_provider not in {None, "searxng"}:
            raise ValueError("SEARCH_PROVIDER must be 'searxng' or blank; public-instance fallbacks are not supported")
        if self.search_provider == "searxng" and not self.searxng_base_url:
            raise ValueError("SEARXNG_BASE_URL is required when SEARCH_PROVIDER=searxng")
