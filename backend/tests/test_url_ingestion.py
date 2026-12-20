"""Unit, SSRF security, and ASGI tests for URL-based OpenAPI ingestion."""

from __future__ import annotations

import io
import json
import socket
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from app.openapi_catalogue import MAX_SPEC_BYTES, build_catalogue, decode_and_validate
from app.url_ingestion import UrlIngestionError, fetch_openapi_from_url, validate_and_resolve_url
from test_validation import asgi_post

CONTACTS_FIXTURE = Path(__file__).parent / "fixtures" / "sample_contacts.yaml"


def _public_resolver(host: str, port: int, type: int = 0) -> list[Any]:  # noqa: A002
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]


class _FakeResponse:
    def __init__(self, status: int, body: bytes, headers: dict[str, str] | None = None, reason: str = "OK") -> None:
        self.status = status
        self.reason = reason
        self._headers = {k.lower(): v for k, v in (headers or {}).items()}
        self._stream = io.BytesIO(body)

    def getheader(self, name: str, default: str | None = None) -> str | None:
        return self._headers.get(name.lower(), default)

    def read(self, n: int = -1) -> bytes:
        return self._stream.read(n)


class _FakeConnection:
    def __init__(self, responses: list[_FakeResponse], requested: list[tuple[str, str, str]]) -> None:
        self._responses = responses
        self._requested = requested
        self.closed = False

    def request(self, method: str, target: str, headers: dict[str, str] | None = None) -> None:
        host = (headers or {}).get("Host", "")
        self._requested.append((method, host, target))

    def getresponse(self) -> _FakeResponse:
        if not self._responses:
            raise AssertionError("Unexpected extra HTTP request")
        return self._responses.pop(0)

    def close(self) -> None:
        self.closed = True


class UrlIngestionTests(unittest.TestCase):
    def test_blocks_invalid_schemes_credentials_ports_and_local_targets(self) -> None:
        bad_urls = [
            "",
            "not-a-url",
            "file:///etc/passwd",
            "ftp://example.com/openapi.yaml",
            "javascript:alert(1)",
            "https://user:pass@example.com/openapi.json",
            "https://example.com/open api.json",
            "http://localhost/openapi.json",
            "http://sub.localhost/openapi.json",
            "http://metadata.google.internal/computeMetadata/v1/",
            "http://127.0.0.1/openapi.json",
            "http://[::1]/openapi.json",
            "http://10.0.0.5/openapi.json",
            "http://172.16.0.1/openapi.json",
            "http://192.168.1.10/openapi.json",
            "http://169.254.169.254/latest/meta-data/",
            "http://[::ffff:127.0.0.1]/openapi.json",
            "https://example.com:8080/openapi.json",
        ]
        for bad in bad_urls:
            with self.subTest(url=bad):
                with self.assertRaises(UrlIngestionError):
                    validate_and_resolve_url(bad, resolver=_public_resolver)

    def test_blocks_hostname_resolving_to_private_ip(self) -> None:
        def evil_resolver(host: str, port: int, type: int = 0) -> list[Any]:  # noqa: A002
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]

        with self.assertRaises(UrlIngestionError):
            validate_and_resolve_url("https://rebind.example.com/openapi.json", resolver=evil_resolver)

        def mixed_resolver(host: str, port: int, type: int = 0) -> list[Any]:  # noqa: A002
            return [
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port)),
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.2", port)),
            ]

        with self.assertRaises(UrlIngestionError):
            validate_and_resolve_url("https://dual.example.com/openapi.json", resolver=mixed_resolver)

    def test_fetched_yaml_matches_uploaded_file_pipeline_exactly_and_fetches_only_spec(self) -> None:
        raw_yaml = CONTACTS_FIXTURE.read_bytes()
        requested: list[tuple[str, str, str]] = []
        responses = [_FakeResponse(200, raw_yaml, {"Content-Type": "application/yaml"})]

        def connector(scheme: str, host: str, ip: str, port: int, timeout: float) -> Any:
            self.assertEqual(scheme, "https")
            self.assertEqual(ip, "93.184.216.34")
            return _FakeConnection(responses, requested)

        filename, body, final_url = fetch_openapi_from_url(
            "https://specs.example.com/v1/sample_contacts.yaml",
            resolver=_public_resolver,
            connector=connector,
        )
        self.assertEqual(filename, "sample_contacts.yaml")
        self.assertEqual(final_url, "https://specs.example.com/v1/sample_contacts.yaml")
        # Exactly ONE request made — zero requests to api.example.com/v1/users etc.
        self.assertEqual(requested, [("GET", "specs.example.com", "/v1/sample_contacts.yaml")])

        from_url_doc = decode_and_validate(filename, body)
        from_file_doc = decode_and_validate("sample_contacts.yaml", raw_yaml)
        self.assertEqual(from_url_doc, from_file_doc)
        self.assertEqual(
            build_catalogue(from_url_doc, filename),
            build_catalogue(from_file_doc, "sample_contacts.yaml"),
        )

    def test_safe_redirect_succeeds_and_ssrf_redirect_blocked(self) -> None:
        raw_json = json.dumps({
            "openapi": "3.0.3",
            "info": {"title": "Redirected API", "version": "1.0.0"},
            "paths": {"/ping": {"get": {"responses": {"200": {"description": "OK"}}}}},
        }).encode("utf-8")

        requested: list[tuple[str, str, str]] = []
        responses = [
            _FakeResponse(302, b"", {"Location": "/canonical/openapi.json"}, "Found"),
            _FakeResponse(200, raw_json, {"Content-Type": "application/json"}),
        ]

        filename, body, final_url = fetch_openapi_from_url(
            "https://specs.example.com/latest",
            resolver=_public_resolver,
            connector=lambda *a: _FakeConnection(responses, requested),
        )
        self.assertEqual(filename, "openapi.json")
        self.assertEqual(final_url, "https://specs.example.com/canonical/openapi.json")
        self.assertEqual(len(requested), 2)

        # Redirect to loopback must be blocked before opening a second connection
        ssrf_res = [_FakeResponse(302, b"", {"Location": "http://127.0.0.1/admin"}, "Found")]
        ssrf_req: list[tuple[str, str, str]] = []
        with self.assertRaises(UrlIngestionError) as ctx:
            fetch_openapi_from_url(
                "https://specs.example.com/evil",
                resolver=_public_resolver,
                connector=lambda *a: _FakeConnection(ssrf_res, ssrf_req),
            )
        self.assertEqual(len(ssrf_req), 1)
        self.assertIn("blocked", str(ctx.exception).lower())

        # Redirect loop (>5 hops) fails clearly
        loop_res = [_FakeResponse(302, b"", {"Location": "/loop"}, "Found") for _ in range(10)]
        with self.assertRaises(UrlIngestionError) as loop_ctx:
            fetch_openapi_from_url(
                "https://specs.example.com/loop",
                resolver=_public_resolver,
                connector=lambda *a: _FakeConnection(loop_res, []),
            )
        self.assertIn("redirect", str(loop_ctx.exception).lower())

    def test_rejects_html_webpage_and_oversized_and_timeout_and_http_errors(self) -> None:
        # HTML content type
        html_res = [_FakeResponse(200, b"<!doctype html><html><body>Docs</body></html>", {"Content-Type": "text/html"})]
        with self.assertRaises(UrlIngestionError) as html_ctx:
            fetch_openapi_from_url(
                "https://docs.example.com/api",
                resolver=_public_resolver,
                connector=lambda *a: _FakeConnection(html_res, []),
            )
        self.assertIn("html", str(html_ctx.exception).lower())

        # Oversized via streaming
        big_res = [_FakeResponse(200, b"x" * (MAX_SPEC_BYTES + 10), {"Content-Type": "application/yaml"})]
        with self.assertRaises(UrlIngestionError) as big_ctx:
            fetch_openapi_from_url(
                "https://specs.example.com/huge.yaml",
                resolver=_public_resolver,
                connector=lambda *a: _FakeConnection(big_res, []),
            )
        self.assertEqual(big_ctx.exception.status_code, 413)

        # HTTP 404
        miss_res = [_FakeResponse(404, b"Not Found", {"Content-Type": "text/plain"}, "Not Found")]
        with self.assertRaises(UrlIngestionError) as miss_ctx:
            fetch_openapi_from_url(
                "https://specs.example.com/missing.yaml",
                resolver=_public_resolver,
                connector=lambda *a: _FakeConnection(miss_res, []),
            )
        self.assertIn("404", str(miss_ctx.exception))

        # Timeout
        def timeout_connector(*a: Any) -> Any:
            raise TimeoutError("timed out")

        with self.assertRaises(UrlIngestionError) as t_ctx:
            fetch_openapi_from_url(
                "https://specs.example.com/slow.yaml",
                timeout=1.0,
                resolver=_public_resolver,
                connector=timeout_connector,
            )
        self.assertEqual(t_ctx.exception.status_code, 504)

    def test_from_url_endpoint_blocks_ssrf_and_returns_identical_payload(self) -> None:
        status, body = asgi_post("/api/specs/from-url", {"url": "http://127.0.0.1:8000/openapi.json"})
        self.assertEqual(status, 422)
        self.assertIn("port", body["detail"].lower())

        status2, body2 = asgi_post("/api/specs/from-url", {"url": "http://127.0.0.1/openapi.json"})
        self.assertEqual(status2, 422)
        self.assertIn("blocked", body2["detail"].lower())

        status3, _ = asgi_post("/api/specs/from-url", {"url": "file:///etc/passwd"})
        self.assertEqual(status3, 400)

        raw_yaml = CONTACTS_FIXTURE.read_bytes()
        with patch("app.routes.specs.fetch_openapi_from_url", return_value=("sample_contacts.yaml", raw_yaml, "https://specs.example.com/sample_contacts.yaml")):
            ok_status, payload = asgi_post("/api/specs/from-url", {"url": "https://specs.example.com/sample_contacts.yaml"})
        self.assertEqual(ok_status, 200)
        self.assertEqual(payload["source_url"], "https://specs.example.com/sample_contacts.yaml")
        self.assertEqual(payload["operation_count"], 4)
        self.assertIn("source_document", payload)


if __name__ == "__main__":
    unittest.main()
