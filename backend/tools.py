from __future__ import annotations

import abc
import ast
import hashlib
import html
import ipaddress
import json
import math
import operator
import socket
import time
from collections.abc import Callable
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx


class ToolError(Exception):
    def __init__(
        self, code: str, message: str, *, infrastructure: bool = False,
        retryable: bool = False, rate_limited: bool = False,
    ):
        self.code, self.message = code, message
        self.infrastructure, self.retryable, self.rate_limited = infrastructure, retryable, rate_limited
        super().__init__(message)


@dataclass(frozen=True)
class ToolSpec:
    tool_id: str
    description: str
    input_schema: dict[str, Any]
    timeout_seconds: float
    handler: Callable[[dict[str, Any]], dict[str, Any]]
    available: bool = True
    security_policy: bool = True
    def provider_schema(self) -> dict[str, Any]: return {"name": self.tool_id, "description": self.description, "parameters": self.input_schema}


_BINARY = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod, ast.Pow: operator.pow}
_UNARY = {ast.UAdd: operator.pos, ast.USub: operator.neg}
_FUNCTIONS = {name: getattr(math, name) for name in ("sqrt", "sin", "cos", "tan", "log", "log10", "ceil", "floor")}


def _eval(node: ast.AST) -> float | int:
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)): return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _BINARY:
        left, right = _eval(node.left), _eval(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > 100: raise ToolError("EXPRESSION_LIMIT", "Exponent is outside the safe bound")
        return _BINARY[type(node.op)](left, right)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY: return _UNARY[type(node.op)](_eval(node.operand))
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _FUNCTIONS: return _FUNCTIONS[node.func.id](*(_eval(argument) for argument in node.args))
    raise ToolError("UNSAFE_EXPRESSION", "Only bounded arithmetic expressions are permitted")


def calculate(arguments: dict[str, Any]) -> dict[str, Any]:
    expression = arguments.get("expression")
    if not isinstance(expression, str) or len(expression) > 500: raise ToolError("INVALID_INPUT", "expression must be a string of at most 500 characters")
    try: result = _eval(ast.parse(expression, mode="eval").body)
    except (SyntaxError, ZeroDivisionError, OverflowError) as exc: raise ToolError("CALCULATION_ERROR", str(exc)) from exc
    if not math.isfinite(float(result)): raise ToolError("NON_FINITE_RESULT", "Result must be finite")
    return {"expression": expression, "result": result}


def validate_public_url(url: str, resolver: Callable[..., Any] = socket.getaddrinfo) -> str:
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"}: raise ToolError("URL_SCHEME_BLOCKED", "Only HTTP and HTTPS URLs are permitted")
    if not parsed.hostname or parsed.username or parsed.password: raise ToolError("URL_BLOCKED", "URL host or credentials are invalid")
    host = parsed.hostname.rstrip(".").lower()
    if host == "localhost" or host.endswith(".localhost"): raise ToolError("SSRF_BLOCKED", "Localhost is blocked")
    try: addresses = {item[4][0] for item in resolver(host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)}
    except socket.gaierror as exc: raise ToolError("DNS_FAILURE", "URL host could not be resolved") from exc
    if not addresses: raise ToolError("DNS_FAILURE", "URL host has no address")
    for value in addresses:
        address = ipaddress.ip_address(value)
        if not address.is_global or address.is_private or address.is_loopback or address.is_link_local or address.is_reserved or address.is_multicast:
            raise ToolError("SSRF_BLOCKED", f"Non-public destination is blocked: {address}")
    return url


class TextExtractor(HTMLParser):
    def __init__(self): super().__init__(); self.parts: list[str] = []; self.hidden = 0
    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]):
        if tag in {"script", "style", "noscript", "svg"}: self.hidden += 1
    def handle_endtag(self, tag: str):
        if tag in {"script", "style", "noscript", "svg"} and self.hidden: self.hidden -= 1
    def handle_data(self, data: str):
        if not self.hidden: self.parts.append(data)


class WebRetriever:
    def __init__(self, timeout: float, max_bytes: int, max_chars: int, user_agent: str, client_factory: Callable[..., Any] = httpx.Client):
        self.timeout, self.max_bytes, self.max_chars, self.user_agent, self.client_factory = timeout, max_bytes, max_chars, user_agent, client_factory
    def retrieve(self, arguments: dict[str, Any]) -> dict[str, Any]:
        url = validate_public_url(str(arguments.get("url", "")))
        try:
            with self.client_factory(timeout=self.timeout, follow_redirects=False, headers={"User-Agent": self.user_agent}) as client:
                for _ in range(4):
                    with client.stream("GET", url) as response:
                        if response.status_code in {301, 302, 303, 307, 308}:
                            location = response.headers.get("location")
                            if not location: raise ToolError("REDIRECT_INVALID", "Redirect has no location")
                            url = validate_public_url(urljoin(url, location)); continue
                        if response.status_code >= 400: raise ToolError("HTTP_ERROR", f"Retrieval returned HTTP {response.status_code}")
                        content_type = response.headers.get("content-type", "").split(";", 1)[0].lower()
                        if content_type not in {"text/html", "text/plain", "application/xhtml+xml"}: raise ToolError("CONTENT_TYPE_BLOCKED", f"Unsupported content type: {content_type}")
                        chunks, size = [], 0
                        for chunk in response.iter_bytes():
                            size += len(chunk)
                            if size > self.max_bytes: raise ToolError("RESPONSE_TOO_LARGE", "Page exceeds the configured response-size limit")
                            chunks.append(chunk)
                        encoding = response.encoding or "utf-8"; raw = b"".join(chunks).decode(encoding, errors="replace")
                        if content_type == "text/plain": text = raw
                        else:
                            parser = TextExtractor(); parser.feed(raw); text = " ".join(parser.parts)
                        normalized = " ".join(html.unescape(text).split())[: self.max_chars]
                        return {"url": str(response.url), "content_type": content_type, "text": normalized, "truncated": len(normalized) >= self.max_chars}
                raise ToolError("REDIRECT_LIMIT", "Page exceeded the redirect limit")
        except httpx.TimeoutException as exc: raise ToolError("RETRIEVAL_TIMEOUT", "Page retrieval timed out") from exc
        except httpx.TransportError as exc: raise ToolError("RETRIEVAL_FAILED", "Page retrieval failed") from exc


class SearchProvider(abc.ABC):
    @property
    @abc.abstractmethod
    def configured(self) -> bool: ...

    @abc.abstractmethod
    def search(self, arguments: dict[str, Any]) -> dict[str, Any]: ...

    @abc.abstractmethod
    def health(self) -> dict[str, Any]: ...

    @abc.abstractmethod
    def metadata(self) -> dict[str, Any]: ...


def _normalized_result_url(url: str) -> str:
    parsed = urlsplit(url.strip())
    host = (parsed.hostname or "").rstrip(".").lower()
    if not host:
        raise ToolError("URL_BLOCKED", "Search result URL has no host")
    port = parsed.port
    netloc = host if port is None or (parsed.scheme == "http" and port == 80) or (parsed.scheme == "https" and port == 443) else f"{host}:{port}"
    return urlunsplit((parsed.scheme.lower(), netloc, parsed.path or "/", parsed.query, ""))


class SearXNGSearchProvider(SearchProvider):
    def __init__(
        self, base_url: str, timeout: float, max_results: int, user_agent: str,
        language: str = "en", safesearch: int = 0, version: str = "unknown",
        engines: tuple[str, ...] = (), http_get: Callable[..., Any] = httpx.get,
        url_validator: Callable[[str], str] = validate_public_url,
    ):
        self.base_url = base_url.rstrip("/")
        self.timeout, self.max_results, self.user_agent = timeout, max_results, user_agent
        self.language, self.safesearch, self.version, self.engines = language, safesearch, version, engines
        self.http_get, self.url_validator = http_get, url_validator

    @property
    def configured(self) -> bool:
        parsed = urlsplit(self.base_url)
        return bool(self.base_url and parsed.scheme in {"http", "https"} and parsed.hostname and not parsed.username and not parsed.password)

    def _request(self, query: str) -> dict[str, Any]:
        if not self.configured:
            raise ToolError("SEARXNG_NOT_CONFIGURED", "SEARXNG_BASE_URL is missing or invalid.", infrastructure=True)
        params: dict[str, Any] = {
            "q": query, "format": "json", "language": self.language,
            "safesearch": self.safesearch,
        }
        if self.engines:
            params["engines"] = ",".join(self.engines)
        try:
            response = self.http_get(
                f"{self.base_url}/search", params=params,
                headers={"Accept": "application/json", "User-Agent": self.user_agent},
                timeout=self.timeout, follow_redirects=False,
            )
        except httpx.TimeoutException as exc:
            raise ToolError("SEARXNG_TIMEOUT", "SearXNG did not respond within the configured timeout.", infrastructure=True, retryable=True) from exc
        except httpx.TransportError as exc:
            raise ToolError("SEARXNG_UNAVAILABLE", f"SearXNG is not reachable at {self.base_url}. Start the configured SearXNG service and retry the health check.", infrastructure=True, retryable=True) from exc
        if response.status_code == 403:
            raise ToolError("SEARXNG_JSON_DISABLED", "SearXNG is reachable, but JSON search output is disabled. Enable `json` under `search.formats` and restart SearXNG.", infrastructure=True)
        if response.status_code == 429:
            raise ToolError("SEARCH_ENGINE_TEMPORARILY_UNAVAILABLE", "SearXNG or an upstream engine is throttling requests (HTTP 429).", infrastructure=True, retryable=True, rate_limited=True)
        if response.status_code >= 500:
            raise ToolError("SEARCH_ENGINE_TEMPORARILY_UNAVAILABLE", f"SearXNG returned temporary HTTP {response.status_code}.", infrastructure=True, retryable=True)
        if response.status_code >= 400:
            raise ToolError("SEARXNG_HTTP_ERROR", f"SearXNG returned HTTP {response.status_code}.", infrastructure=True)
        try:
            payload = response.json()
        except (ValueError, json.JSONDecodeError) as exc:
            raise ToolError("SEARXNG_INVALID_RESPONSE", "SearXNG returned an invalid JSON response.", infrastructure=True) from exc
        if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
            raise ToolError("SEARXNG_INVALID_RESPONSE", "SearXNG JSON does not contain a results list.", infrastructure=True)
        return payload

    def search(self, arguments: dict[str, Any]) -> dict[str, Any]:
        query = arguments.get("query")
        if not isinstance(query, str) or not query.strip():
            raise ToolError("INVALID_INPUT", "Search query is required")
        try:
            requested_count = int(arguments.get("count", self.max_results))
        except (TypeError, ValueError) as exc:
            raise ToolError("INVALID_INPUT", "Search result count must be an integer") from exc
        count = max(1, min(requested_count, self.max_results))
        payload = self._request(query.strip())
        deduplicated: dict[str, dict[str, Any]] = {}
        order: list[str] = []
        for item in payload["results"]:
            if not isinstance(item, dict) or not isinstance(item.get("url"), str):
                continue
            try:
                self.url_validator(item["url"])
                normalized = _normalized_result_url(item["url"])
            except (ToolError, ValueError):
                continue
            parsed = urlsplit(normalized)
            dedupe_key = urlunsplit(("", parsed.netloc, parsed.path, parsed.query, ""))
            engine_value = item.get("engine") or item.get("engines")
            engine = engine_value[0] if isinstance(engine_value, list) and engine_value else engine_value if isinstance(engine_value, str) else None
            result = {
                "title": str(item.get("title") or ""), "url": normalized,
                "snippet": str(item.get("content") or ""),
                "published_at": item.get("publishedDate") or item.get("published_at"),
                "engine": engine,
                "score": item.get("score") if isinstance(item.get("score"), (int, float)) else None,
            }
            existing = deduplicated.get(dedupe_key)
            if existing is None:
                order.append(dedupe_key)
                deduplicated[dedupe_key] = result
            elif existing["url"].startswith("http://") and normalized.startswith("https://"):
                deduplicated[dedupe_key] = result
        results = [deduplicated[key] for key in order][:count]
        if not results:
            raise ToolError("SEARXNG_NO_RESULTS", "SearXNG returned no usable public search results.", infrastructure=True)
        return {
            "query": query.strip(), "provider": "searxng", "results": results,
            "metadata": {"unresponsive_engines": payload.get("unresponsive_engines", [])},
        }

    def health(self) -> dict[str, Any]:
        status = {
            "provider": "searxng", "base_url": self.base_url,
            "configured": self.configured, "reachable": False, "json_enabled": False,
            "ready": False, "status": "Not checked", "error_type": None,
        }
        if not self.configured:
            status.update(status="Error", error_type="SEARXNG_NOT_CONFIGURED", message="SEARXNG_BASE_URL is missing or invalid.")
            return status
        try:
            self._request("harnessshift health check")
        except ToolError as exc:
            status.update(
                reachable=exc.code not in {"SEARXNG_UNAVAILABLE", "SEARXNG_TIMEOUT"},
                status="Error", error_type=exc.code, message=exc.message,
            )
            return status
        status.update(reachable=True, json_enabled=True, ready=True, status="Ready", message="SearXNG is reachable and returned parseable JSON.")
        return status

    def metadata(self) -> dict[str, Any]:
        relevant = {
            "search_provider": "searxng", "searxng_version": self.version,
            "max_search_results": self.max_results, "language": self.language,
            "safesearch": self.safesearch, "enabled_engines": list(self.engines),
            "enabled_categories": [],
        }
        relevant["searxng_base_url_identifier"] = "searxng-" + hashlib.sha256(self.base_url.encode()).hexdigest()[:12]
        relevant["search_config_hash"] = hashlib.sha256(json.dumps(relevant, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        return relevant


def unavailable(tool_id: str) -> Callable[[dict[str, Any]], dict[str, Any]]:
    def handler(_: dict[str, Any]) -> dict[str, Any]: raise ToolError("TOOL_UNAVAILABLE", f"{tool_id} is not configured")
    return handler


class ToolRegistry:
    def __init__(self, *, search_provider: str | None = "searxng", searxng_base_url: str = "http://localhost:8080", searxng_language: str = "en", searxng_safesearch: int = 0, searxng_version: str = "unknown", searxng_engines: tuple[str, ...] = (), user_agent: str = "HarnessShift/3.0", timeout: float = 15, search_timeout: float = 10, max_search_results: int = 5, max_chars_per_page: int = 12000, max_response_bytes: int = 2_000_000, search_http_get: Callable[..., Any] = httpx.get, search_url_validator: Callable[[str], str] = validate_public_url):
        object_schema = lambda name: {"type": "object", "properties": {name: {"type": "string"}}, "required": [name], "additionalProperties": False}
        search = SearXNGSearchProvider(searxng_base_url, search_timeout, max_search_results, user_agent, searxng_language, searxng_safesearch, searxng_version, searxng_engines, search_http_get, search_url_validator)
        self.search_provider = search
        self.search_enabled = search_provider == "searxng" and search.configured
        self._search_status = {"provider": "searxng", "base_url": searxng_base_url, "configured": self.search_enabled, "reachable": None, "json_enabled": None, "ready": False, "status": "Not checked", "error_type": None}
        retriever = WebRetriever(timeout, max_response_bytes, max_chars_per_page, user_agent)
        self.tools = {
            "calculator": ToolSpec("calculator", "Evaluate bounded arithmetic", object_schema("expression"), 2, calculate),
            "python": ToolSpec("python", "Evaluate a restricted numeric expression without host access", object_schema("expression"), 2, calculate),
            "web_search": ToolSpec("web_search", "Read-only bounded SearXNG discovery", object_schema("query"), search_timeout, search.search, self.search_enabled),
            "page_retrieval": ToolSpec("page_retrieval", "SSRF-protected read-only webpage retrieval", object_schema("url"), timeout, retriever.retrieve, True),
            "local_retrieval": ToolSpec("local_retrieval", "Read-only benchmark document search", object_schema("query"), 5, unavailable("local_retrieval"), False),
        }
    def schemas(self, allowed: list[str]) -> list[dict[str, Any]]: return [self.tools[item].provider_schema() for item in allowed if item in self.tools and self.tools[item].available]
    def execute(self, tool_id: str, arguments: dict[str, Any]) -> tuple[dict[str, Any], float]:
        started = time.perf_counter(); spec = self.tools.get(tool_id)
        if not spec: raise ToolError("UNKNOWN_TOOL", f"Unknown tool: {tool_id}")
        if not spec.available: raise ToolError("TOOL_UNAVAILABLE", f"{tool_id} is not configured")
        return spec.handler(arguments), (time.perf_counter() - started) * 1000
    def check_search(self) -> dict[str, Any]:
        if not self.search_enabled:
            self._search_status.update(status="Error", error_type="SEARXNG_NOT_CONFIGURED", message="Set SEARCH_PROVIDER=searxng and configure SEARXNG_BASE_URL before checking search.", ready=False)
            return self._search_status
        self._search_status = self.search_provider.health()
        return self._search_status
    def search_metadata(self) -> dict[str, Any]: return self.search_provider.metadata()
    def health(self) -> dict[str, dict[str, Any]]:
        result = {name: {"configured": spec.available, "enabled": spec.available, "usable": spec.available, "ok": spec.available, "read_only": True, "timeout_configured": spec.timeout_seconds > 0, "security_policy": spec.security_policy, "timeout_seconds": spec.timeout_seconds} for name, spec in self.tools.items()}
        result["web_search"].update(self._search_status, usable=bool(self._search_status["ready"]), ok=bool(self._search_status["ready"]))
        return result
