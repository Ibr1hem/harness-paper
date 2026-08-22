from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    database_path: Path
    provider_mode: str
    cors_origins: tuple[str, ...]
    export_root: Path
    openai_base_url: str = "https://api.openai.com/v1"
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    search_provider: str | None = None
    search_base_url: str = "https://api.search.brave.com/res/v1/web/search"
    user_agent: str = "HarnessShift/3.0 (+research; read-only)"
    max_search_results: int = 5
    max_pages_per_run: int = 3
    max_chars_per_page: int = 12000
    web_timeout_seconds: float = 15
    web_max_response_bytes: int = 2_000_000

    @classmethod
    def from_env(cls) -> Settings:
        root = Path(__file__).resolve().parents[1]
        mode = os.getenv("HARNESSHIFT_PROVIDER_MODE", "disabled").lower()
        if mode not in {"disabled", "mock", "live"}:
            raise ValueError("HARNESSHIFT_PROVIDER_MODE must be disabled, mock, or live")
        return cls(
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
            search_provider=os.getenv("SEARCH_PROVIDER") or None,
            search_base_url=os.getenv("SEARCH_BASE_URL", "https://api.search.brave.com/res/v1/web/search"),
            user_agent=os.getenv("USER_AGENT", "HarnessShift/3.0 (+research; read-only)"),
            max_search_results=int(os.getenv("MAX_SEARCH_RESULTS", "5")),
            max_pages_per_run=int(os.getenv("MAX_PAGES_PER_RUN", "3")),
            max_chars_per_page=int(os.getenv("MAX_CHARS_PER_PAGE", "12000")),
            web_timeout_seconds=float(os.getenv("WEB_TIMEOUT_SECONDS", "15")),
            web_max_response_bytes=int(os.getenv("WEB_MAX_RESPONSE_BYTES", "2000000")),
        )
