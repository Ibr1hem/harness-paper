from __future__ import annotations

import ast
import html
import ipaddress
import math
import operator
import socket
import time
from collections.abc import Callable
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx


class ToolError(Exception):
    def __init__(self, code: str, message: str): self.code, self.message = code, message; super().__init__(message)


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


class BraveSearchProvider:
    def __init__(self, base_url: str, api_key: str | None, timeout: float, max_results: int, user_agent: str): self.base_url, self.api_key, self.timeout, self.max_results, self.user_agent = base_url, api_key, timeout, max_results, user_agent
    @property
    def configured(self) -> bool: return bool(self.api_key)
    def search(self, arguments: dict[str, Any]) -> dict[str, Any]:
        if not self.api_key: raise ToolError("SEARCH_UNAVAILABLE", "Web search is not configured. Add SEARCH_PROVIDER and SEARCH_API_KEY to the backend environment.")
        query = arguments.get("query")
        if not isinstance(query, str) or not query.strip(): raise ToolError("INVALID_INPUT", "Search query is required")
        count = min(int(arguments.get("count", self.max_results)), self.max_results)
        try:
            response = httpx.get(self.base_url, params={"q": query, "count": count}, headers={"X-Subscription-Token": self.api_key, "Accept": "application/json", "User-Agent": self.user_agent}, timeout=self.timeout, follow_redirects=False)
        except httpx.TimeoutException as exc: raise ToolError("SEARCH_TIMEOUT", "Web search timed out") from exc
        except httpx.TransportError as exc: raise ToolError("SEARCH_FAILED", "Web search failed") from exc
        if response.status_code >= 400: raise ToolError("SEARCH_FAILED", f"Search provider returned HTTP {response.status_code}")
        results = [{"title": item.get("title", ""), "url": item.get("url", ""), "snippet": item.get("description", ""), "published_at": item.get("age")} for item in response.json().get("web", {}).get("results", [])[:count]]
        return {"query": query, "results": results}


def unavailable(tool_id: str) -> Callable[[dict[str, Any]], dict[str, Any]]:
    def handler(_: dict[str, Any]) -> dict[str, Any]: raise ToolError("TOOL_UNAVAILABLE", f"{tool_id} is not configured")
    return handler


class ToolRegistry:
    def __init__(self, *, search_provider: str | None = None, search_base_url: str = "", search_api_key: str | None = None, user_agent: str = "HarnessShift/3.0", timeout: float = 15, max_search_results: int = 5, max_chars_per_page: int = 12000, max_response_bytes: int = 2_000_000):
        object_schema = lambda name: {"type": "object", "properties": {name: {"type": "string"}}, "required": [name], "additionalProperties": False}
        search = BraveSearchProvider(search_base_url, search_api_key, timeout, max_search_results, user_agent)
        retriever = WebRetriever(timeout, max_response_bytes, max_chars_per_page, user_agent)
        self.tools = {
            "calculator": ToolSpec("calculator", "Evaluate bounded arithmetic", object_schema("expression"), 2, calculate),
            "python": ToolSpec("python", "Evaluate a restricted numeric expression without host access", object_schema("expression"), 2, calculate),
            "web_search": ToolSpec("web_search", "Read-only bounded web search", object_schema("query"), timeout, search.search, search_provider == "brave" and search.configured),
            "page_retrieval": ToolSpec("page_retrieval", "SSRF-protected read-only webpage retrieval", object_schema("url"), timeout, retriever.retrieve, True),
            "local_retrieval": ToolSpec("local_retrieval", "Read-only benchmark document search", object_schema("query"), 5, unavailable("local_retrieval"), False),
        }
    def schemas(self, allowed: list[str]) -> list[dict[str, Any]]: return [self.tools[item].provider_schema() for item in allowed if item in self.tools and self.tools[item].available]
    def execute(self, tool_id: str, arguments: dict[str, Any]) -> tuple[dict[str, Any], float]:
        started = time.perf_counter(); spec = self.tools.get(tool_id)
        if not spec: raise ToolError("UNKNOWN_TOOL", f"Unknown tool: {tool_id}")
        if not spec.available: raise ToolError("TOOL_UNAVAILABLE", f"{tool_id} is not configured")
        return spec.handler(arguments), (time.perf_counter() - started) * 1000
    def health(self) -> dict[str, dict[str, Any]]:
        return {name: {"configured": spec.available, "enabled": spec.available, "usable": spec.available, "ok": spec.available, "read_only": True, "timeout_configured": spec.timeout_seconds > 0, "security_policy": spec.security_policy, "timeout_seconds": spec.timeout_seconds} for name, spec in self.tools.items()}
