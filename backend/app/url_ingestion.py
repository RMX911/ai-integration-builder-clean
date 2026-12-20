"""SSRF-safe HTTP/HTTPS fetcher for OpenAPI specification documents only.

Strict security boundaries:
- Retrieves ONLY the single OpenAPI/Swagger specification document at the supplied URL.
- Blocks localhost, loopback, private, link-local, multicast, reserved, and unspecified IPs.
- Re-validates every HTTP redirect target before connecting (max 5 redirects).
- Connects directly to the validated resolved IP address (mitigates DNS rebinding TOCTOU)
  while preserving the original Host header and TLS SNI hostname verification.
- Enforces response size limit (2 MB) and strict request timeout (10s).
- Rejects HTML webpages and unsupported binary formats; never executes code or calls any
  API endpoint described inside the fetched specification.
"""

from __future__ import annotations

import http.client
import ipaddress
import socket
import ssl
from typing import Any, Callable
from urllib.parse import urljoin, urlsplit, urlunsplit

from app.openapi_catalogue import MAX_SPEC_BYTES

DEFAULT_TIMEOUT_SECONDS = 10.0
MAX_REDIRECTS = 5
ALLOWED_PORTS = {80, 443}
_BLOCKED_HOSTNAMES = {
    "localhost",
    "localhost.localdomain",
    "metadata.google.internal",
    "metadata",
}
_REDIRECT_STATUSES = {301, 302, 303, 307, 308}


class UrlIngestionError(ValueError):
    """Raised when a remote URL cannot be safely fetched as an OpenAPI document."""

    def __init__(self, message: str, status_code: int = 422) -> None:
        super().__init__(message)
        self.status_code = status_code


def _is_public_ip(raw_ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(raw_ip)
    except ValueError:
        return False
    # Unwrap IPv4-mapped IPv6 addresses (e.g., ::ffff:127.0.0.1)
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    if (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
        or not addr.is_global
    ):
        return False
    return True


def validate_and_resolve_url(
    raw_url: str,
    *,
    resolver: Callable[..., list[Any]] | None = None,
) -> tuple[str, str, int, str, str]:
    """Validate an HTTP/HTTPS URL and resolve a verified public IP.

    Returns (normalized_url, scheme, port, hostname, resolved_ip).
    """
    if not isinstance(raw_url, str) or not raw_url.strip():
        raise UrlIngestionError("Enter an HTTP or HTTPS URL pointing to an OpenAPI JSON or YAML specification.", 400)

    cleaned = raw_url.strip()
    if any(ch.isspace() for ch in cleaned):
        raise UrlIngestionError("The URL must not contain whitespace.", 400)

    parsed = urlsplit(cleaned)
    scheme = (parsed.scheme or "").lower()
    if scheme not in {"http", "https"}:
        raise UrlIngestionError(
            "Only http:// and https:// URLs are supported for specification ingestion.",
            400,
        )
    if parsed.username or parsed.password:
        raise UrlIngestionError(
            "URLs with embedded credentials are blocked. Provide a publicly accessible OpenAPI document URL.",
            400,
        )
    hostname = (parsed.hostname or "").strip().rstrip(".").lower()
    if not hostname:
        raise UrlIngestionError("The URL must include a valid hostname.", 400)
    if hostname in _BLOCKED_HOSTNAMES or hostname.endswith(".localhost") or hostname.endswith(".local"):
        raise UrlIngestionError(
            "Local and internal hostnames are blocked. Provide a publicly accessible OpenAPI specification URL.",
            422,
        )

    try:
        port = parsed.port or (443 if scheme == "https" else 80)
    except ValueError as exc:
        raise UrlIngestionError("The URL contains an invalid port number.", 400) from exc
    if port not in ALLOWED_PORTS:
        raise UrlIngestionError(
            f"Port {port} is not permitted. Only standard HTTP (80) and HTTPS (443) ports are allowed.",
            422,
        )

    # Check literal IP addresses before DNS lookup
    try:
        literal = ipaddress.ip_address(hostname)
    except ValueError:
        literal = None
    if literal is not None:
        if not _is_public_ip(str(literal)):
            raise UrlIngestionError(
                "Private, loopback, and link-local IP addresses are blocked for security.",
                422,
            )
        resolved_ip = str(literal)
    else:
        lookup = resolver or socket.getaddrinfo
        try:
            infos = lookup(hostname, port, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise UrlIngestionError(
                f"Could not resolve hostname '{hostname}'. Check the URL and try again.",
                502,
            ) from exc
        if not infos:
            raise UrlIngestionError(f"Hostname '{hostname}' did not resolve to any IP address.", 502)
        ips = [info[4][0] for info in infos if info and len(info) >= 5 and info[4]]
        if not ips:
            raise UrlIngestionError(f"Hostname '{hostname}' did not resolve to a valid IP address.", 502)
        for candidate_ip in ips:
            if not _is_public_ip(candidate_ip):
                raise UrlIngestionError(
                    f"Hostname '{hostname}' resolves to a restricted/non-public IP address and was blocked.",
                    422,
                )
        resolved_ip = ips[0]

    # Strip fragment safely; keep path and query intact
    normalized = urlunsplit((scheme, parsed.netloc, parsed.path or "/", parsed.query, ""))
    return normalized, scheme, port, hostname, resolved_ip


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """Connects directly to a pre-validated IP while verifying TLS cert/SNI for hostname."""

    def __init__(
        self,
        hostname: str,
        resolved_ip: str,
        port: int,
        timeout: float,
    ) -> None:
        self._tls_hostname = hostname
        self._resolved_ip = resolved_ip
        super().__init__(resolved_ip, port=port, timeout=timeout, context=ssl.create_default_context())

    def connect(self) -> None:
        raw_sock = socket.create_connection((self._resolved_ip, self.port), self.timeout, self.source_address)
        try:
            self.sock = self._context.wrap_socket(raw_sock, server_hostname=self._tls_hostname)
        except Exception:
            raw_sock.close()
            raise


class _PinnedHTTPConnection(http.client.HTTPConnection):
    def __init__(self, resolved_ip: str, port: int, timeout: float) -> None:
        super().__init__(resolved_ip, port=port, timeout=timeout)


def _derive_spec_filename(url: str, content_type: str, body: bytes) -> str:
    path = urlsplit(url).path
    tail = path.rsplit("/", 1)[-1] if "/" in path else ""
    ext = tail.rsplit(".", 1)[-1].lower() if "." in tail else ""

    ct = (content_type or "").split(";", 1)[0].strip().lower()
    head = body.lstrip()[:200].lower()

    # Explicitly refuse ordinary HTML webpages
    if ct in {"text/html", "application/xhtml+xml"} or head.startswith((b"<!doctype html", b"<html")):
        raise UrlIngestionError(
            "This URL returned an HTML webpage, not an OpenAPI specification. "
            "Provide a direct URL to an OpenAPI JSON or YAML file.",
            422,
        )

    if ct.startswith(("image/", "audio/", "video/", "font/")) or ct in {
        "application/pdf",
        "application/zip",
        "application/gzip",
        "application/octet-stream",
    }:
        if ext not in {"json", "yaml", "yml"}:
            raise UrlIngestionError(
                f"Unsupported content type '{ct}'. Provide a direct OpenAPI JSON or YAML document URL.",
                422,
            )

    if ext in {"json", "yaml", "yml"}:
        return tail or f"openapi.{ext}"
    if ct in {"application/json", "text/json"} or ct.endswith("+json"):
        return "openapi.json"
    if "yaml" in ct:
        return "openapi.yaml"
    if body.lstrip().startswith(b"{"):
        return "openapi.json"
    if ct in {"text/plain", ""}:
        return "openapi.yaml"

    raise UrlIngestionError(
        f"Unsupported format (Content-Type: '{ct or 'unknown'}'). Provide a direct OpenAPI JSON or YAML URL.",
        422,
    )


def _default_open_connection(
    scheme: str,
    hostname: str,
    resolved_ip: str,
    port: int,
    timeout: float,
) -> http.client.HTTPConnection:
    if scheme == "https":
        return _PinnedHTTPSConnection(hostname, resolved_ip, port, timeout)
    return _PinnedHTTPConnection(resolved_ip, port, timeout)


def fetch_openapi_from_url(
    raw_url: str,
    *,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    max_bytes: int = MAX_SPEC_BYTES,
    max_redirects: int = MAX_REDIRECTS,
    resolver: Callable[..., list[Any]] | None = None,
    connector: Callable[[str, str, str, int, float], http.client.HTTPConnection] | None = None,
) -> tuple[str, bytes, str]:
    """Safely fetch an OpenAPI document from a public HTTP/HTTPS URL.

    Returns (derived_filename, body_bytes, final_url).
    """
    current_url = raw_url
    open_conn = connector or _default_open_connection

    for hop in range(max_redirects + 1):
        normalized, scheme, port, hostname, resolved_ip = validate_and_resolve_url(
            current_url,
            resolver=resolver,
        )
        parts = urlsplit(normalized)
        request_target = parts.path or "/"
        if parts.query:
            request_target += f"?{parts.query}"
        host_header = hostname if port in {80, 443} else f"{hostname}:{port}"

        conn: http.client.HTTPConnection | None = None
        try:
            conn = open_conn(scheme, hostname, resolved_ip, port, timeout)
            conn.request(
                "GET",
                request_target,
                headers={
                    "Host": host_header,
                    "Accept": "application/json, application/yaml, text/yaml, text/plain;q=0.8",
                    "User-Agent": "API-Integration-Builder/0.1 (OpenAPI-Spec-Fetcher)",
                    "Accept-Encoding": "identity",
                },
            )
            response = conn.getresponse()
            status = response.status

            if status in _REDIRECT_STATUSES:
                location = response.getheader("Location")
                if not location:
                    raise UrlIngestionError("The remote server returned a redirect without a Location header.", 502)
                if hop >= max_redirects:
                    raise UrlIngestionError(f"Too many redirects (maximum {max_redirects}). Provide the final OpenAPI document URL directly.", 502)
                current_url = urljoin(normalized, location.strip())
                continue

            if status >= 400:
                raise UrlIngestionError(
                    f"Could not fetch specification from URL (HTTP {status} {response.reason}). "
                    "Verify the document is publicly accessible without authentication.",
                    502 if status >= 500 else 422,
                )

            content_length = response.getheader("Content-Length")
            if content_length and content_length.strip().isdigit() and int(content_length.strip()) > max_bytes:
                raise UrlIngestionError(
                    "The remote specification exceeds the 2 MB size limit.",
                    413,
                )

            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = response.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise UrlIngestionError(
                        "The remote specification exceeds the 2 MB size limit.",
                        413,
                    )
                chunks.append(chunk)

            body = b"".join(chunks)
            if not body.strip():
                raise UrlIngestionError("The remote URL returned an empty response body.", 422)

            content_type = response.getheader("Content-Type") or ""
            filename = _derive_spec_filename(normalized, content_type, body)
            return filename, body, normalized
        except UrlIngestionError:
            raise
        except (TimeoutError, socket.timeout) as exc:
            raise UrlIngestionError(
                f"Fetching the specification timed out after {int(timeout)} seconds.",
                504,
            ) from exc
        except ssl.SSLError as exc:
            raise UrlIngestionError(
                f"TLS/SSL verification failed while connecting to '{hostname}': {exc}.",
                502,
            ) from exc
        except (OSError, http.client.HTTPException) as exc:
            raise UrlIngestionError(
                f"Could not retrieve the specification from '{hostname}': {exc}.",
                502,
            ) from exc
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    raise UrlIngestionError("Too many redirects while fetching the specification.", 502)
