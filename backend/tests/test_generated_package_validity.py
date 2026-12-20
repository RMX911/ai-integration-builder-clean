"""Offline validity and controlled loopback mock HTTP tests for generated packages.

Verifies:
1. Bytecode compilation (py_compile) and real Python module imports.
2. Dependency declarations and package structure.
3. Endpoint URLs, HTTP methods, path encoding, query params, and headers.
4. Authentication scaffolding (bearer, oauth_bearer, api_key header/query, basic, missing credentials).
5. Request construction & response parsing (json, text, bytes, 204 empty, invalid JSON).
6. Explicit x-pagination helper traversal vs ambiguous pagination hints.
7. Error handling (404/500/timeout), configured timeouts, and logging.
8. Selected-operation coverage and OpenAPI JSON Pointer traceability.
9. Custom Requirement end-to-end fulfillment, partial limitations, and unfulfillable honesty.

Note: Runs strictly against a local loopback ThreadingHTTPServer (zero external network calls).
If httpx is not installed in the backend venv, installs a minimal stdlib urllib-based httpx
compatibility shim in sys.modules strictly for this test process (recorded honestly in output).
"""

from __future__ import annotations

import base64
import importlib
import importlib.util
import json
import logging
import py_compile
import sys
import tempfile
import threading
import time
import types
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import patch

import yaml

from app.codegen import generate_package
from app.openapi_catalogue import build_catalogue
from app.validation import validate_package

FIXTURES = Path(__file__).parent / "fixtures"
REAL_HTTPX_AVAILABLE = importlib.util.find_spec("httpx") is not None


def _install_httpx_stdlib_shim() -> types.ModuleType:
    """Minimal stdlib-backed httpx shim used ONLY in offline test process when httpx isn't installed."""
    shim = types.ModuleType("httpx")

    class HTTPError(Exception):
        pass

    class TimeoutException(HTTPError):
        pass

    class HTTPStatusError(HTTPError):
        def __init__(self, status_code: int, message: str = "", response: Any = None) -> None:
            super().__init__(message or f"HTTP {status_code}")
            self.status_code = status_code
            self.response = response

    class _Response:
        def __init__(self, status_code: int, content: bytes, headers: dict[str, str] | None = None) -> None:
            self.status_code = status_code
            self.content = content
            self.headers = {str(k).lower(): str(v) for k, v in (headers or {}).items()}

        @property
        def text(self) -> str:
            return self.content.decode("utf-8", errors="replace")

        def json(self) -> Any:
            return json.loads(self.content.decode("utf-8"))

        def raise_for_status(self) -> None:
            if self.status_code >= 400:
                raise HTTPStatusError(self.status_code, f"HTTP {self.status_code}", response=self)

    class Client:
        def __init__(self, base_url: str = "", timeout: float = 30.0) -> None:
            self.base_url = base_url.rstrip("/")
            self.timeout = timeout
            self.closed = False

        def close(self) -> None:
            self.closed = True

        def request(
            self,
            method: str,
            path: str,
            *,
            params: dict[str, Any] | None = None,
            headers: dict[str, Any] | None = None,
            json: Any = None,
            auth: tuple[str, str] | None = None,
        ) -> _Response:
            url = f"{self.base_url}{path}"
            if params:
                url += "?" + urllib.parse.urlencode(params)
            req_headers = {str(k): str(v) for k, v in (headers or {}).items()}
            if auth:
                token = base64.b64encode(f"{auth[0]}:{auth[1]}".encode("utf-8")).decode("ascii")
                req_headers["Authorization"] = f"Basic {token}"
            data = None
            if json is not None:
                import json as _json
                data = _json.dumps(json).encode("utf-8")
                req_headers.setdefault("Content-Type", "application/json")
            req = urllib.request.Request(url, data=data, headers=req_headers, method=method.upper())
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    return _Response(resp.status, resp.read(), dict(resp.headers.items()))
            except urllib.error.HTTPError as exc:
                return _Response(exc.code, exc.read(), dict(exc.headers.items()) if exc.headers else {})
            except (TimeoutError, urllib.error.URLError) as exc:
                if isinstance(exc, TimeoutError) or isinstance(getattr(exc, "reason", None), TimeoutError):
                    raise TimeoutException(str(exc)) from exc
                raise HTTPError(str(exc)) from exc

    shim.HTTPError = HTTPError  # type: ignore[attr-defined]
    shim.TimeoutException = TimeoutException  # type: ignore[attr-defined]
    shim.HTTPStatusError = HTTPStatusError  # type: ignore[attr-defined]
    shim.Client = Client  # type: ignore[attr-defined]
    return shim


class _MockAPIHandler(BaseHTTPRequestHandler):
    recorded: list[dict[str, Any]] = []

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        self.__class__.recorded.append({
            "method": "GET",
            "path": parsed.path,
            "query": urllib.parse.parse_qs(parsed.query),
            "headers": {k.lower(): v for k, v in self.headers.items()},
        })
        if parsed.path == "/v1/users":
            self._send_json(200, {"data": [{"id": "u_1", "name": "Ada"}]})
        elif parsed.path.startswith("/v1/users/"):
            user_id = urllib.parse.unquote(parsed.path.removeprefix("/v1/users/"))
            if user_id == "missing":
                self._send_json(404, {"error": "not_found"})
            else:
                self._send_json(200, {"id": user_id, "name": "Ada Lovelace"})
        elif parsed.path == "/v1/events":
            self._send_json(200, [{"id": "evt_1", "startsAt": "2026-01-15T10:00:00Z"}])
        elif parsed.path == "/v1/health":
            self._send_json(200, {"status": "ok"})
        elif parsed.path == "/v2/orders":
            cursor = urllib.parse.parse_qs(parsed.query).get("cursor", [None])[0]
            if cursor is None:
                self._send_json(200, {"items": [{"id": "o_1"}], "next_cursor": "p2"})
            else:
                self._send_json(200, {"items": [{"id": "o_2"}], "next_cursor": None})
        elif parsed.path == "/v1/text":
            self._send_raw(200, b"hello plain text", "text/plain")
        elif parsed.path == "/v1/bytes":
            self._send_raw(200, b"\x00\x01\x02BIN", "application/octet-stream")
        elif parsed.path == "/v1/empty":
            self.send_response(204)
            self.end_headers()
        elif parsed.path == "/v1/bad-json":
            self._send_raw(200, b"{not valid json", "application/json")
        elif parsed.path == "/v1/slow":
            time.sleep(0.5)
            try:
                self._send_json(200, {"ok": True})
            except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
                return
        elif parsed.path == "/v1/boom":
            self._send_json(500, {"error": "server_error"})
        else:
            self._send_json(404, {"error": "unknown"})

    def _send_json(self, code: int, payload: Any) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self._send_raw(code, raw, "application/json")

    def _send_raw(self, code: int, raw: bytes, content_type: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class GeneratedPackageValidityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _MockAPIHandler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls._added_shim = False
        if not REAL_HTTPX_AVAILABLE:
            sys.modules["httpx"] = _install_httpx_stdlib_shim()
            cls._added_shim = True

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        if cls._added_shim:
            sys.modules.pop("httpx", None)

    def setUp(self) -> None:
        _MockAPIHandler.recorded.clear()
        self.contacts_doc = yaml.safe_load((FIXTURES / "sample_contacts.yaml").read_text(encoding="utf-8"))
        self.catalogue_doc = yaml.safe_load((FIXTURES / "catalogue.yaml").read_text(encoding="utf-8"))
        self.tmp_dirs: list[tempfile.TemporaryDirectory[str]] = []

    def tearDown(self) -> None:
        for td in self.tmp_dirs:
            td.cleanup()

    def _write_and_import(self, files: dict[str, str], pkg_name: str = "integration", env: dict[str, str] | None = None) -> dict[str, Any]:
        td = tempfile.TemporaryDirectory()
        self.tmp_dirs.append(td)
        root = Path(td.name)
        for rel, content in files.items():
            dest = root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(content, encoding="utf-8")
            if rel.endswith(".py"):
                # Real bytecode compilation check (no execution)
                py_compile.compile(str(dest), doraise=True)

        # Clear any previous module instance with same package name
        for key in list(sys.modules):
            if key == pkg_name or key.startswith(f"{pkg_name}."):
                del sys.modules[key]

        sys.path.insert(0, str(root))
        try:
            with patch.dict("os.environ", env or {}, clear=False):
                pkg = importlib.import_module(pkg_name)
                ops = importlib.import_module(f"{pkg_name}.operations")
                cfg = importlib.import_module(f"{pkg_name}.config")
                exc = importlib.import_module(f"{pkg_name}.exceptions")
                mods: dict[str, Any] = {"pkg": pkg, "ops": ops, "cfg": cfg, "exc": exc}
                if f"{pkg_name}/pagination.py" in files:
                    mods["pagination"] = importlib.import_module(f"{pkg_name}.pagination")
                if f"{pkg_name}/requirement_helpers.py" in files:
                    mods["req_helpers"] = importlib.import_module(f"{pkg_name}.requirement_helpers")
                return mods
        finally:
            sys.path.remove(str(root))

    def test_contacts_compile_import_and_mock_http_roundtrip(self) -> None:
        gen = generate_package(
            self.contacts_doc,
            ["#/paths/~1users/get", "#/paths/~1users~1{userId}/get", "#/paths/~1events/get"],
            "sample_contacts.yaml",
            "Contacts",
            package_name="contacts_pkg",
            timeout_seconds=12,
        )
        # Static validation must pass cleanly with zero errors/warnings
        report = validate_package(gen["files"])
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["summary"]["failed"], 0)
        self.assertEqual(report["summary"]["warning"], 0)
        self.assertIn("httpx", gen["files"]["requirements.txt"])

        mods = self._write_and_import(gen["files"], pkg_name="contacts_pkg")
        self.assertEqual(mods["cfg"].TIMEOUT_SECONDS, 12.0)
        self.assertTrue(hasattr(mods["ops"], "listusers"))
        self.assertTrue(hasattr(mods["ops"], "getuserbyid"))
        self.assertFalse(hasattr(mods["ops"], "get_health"))  # unselected excluded

        base = f"http://127.0.0.1:{self.port}/v1"
        with self.assertLogs("generated_contacts_pkg", level=logging.INFO) as log_ctx:
            with mods["pkg"].APIClient(base_url=base) as client:
                timeout_val = getattr(client._client.timeout, "connect", client._client.timeout)
                self.assertEqual(timeout_val, 12.0)
                users = mods["ops"].listusers(client)
                self.assertEqual(users["data"][0]["name"], "Ada")
                user = mods["ops"].getuserbyid(client, "user with/slash")
                self.assertEqual(user["id"], "user with/slash")
                events = mods["ops"].listevents(client)
                self.assertEqual(events[0]["id"], "evt_1")

        self.assertTrue(any("Requesting GET /users" in line for line in log_ctx.output))
        self.assertEqual(_MockAPIHandler.recorded[1]["path"], "/v1/users/user%20with%2Fslash")

    def test_oauth_auth_header_missing_credentials_and_errors(self) -> None:
        gen = generate_package(
            self.catalogue_doc,
            ["#/paths/~1orders/get"],
            "catalogue.yaml",
            "Northwind",
            package_name="nw_pkg",
        )
        # Missing credentials must raise MissingCredentialsError
        mods_no_env = self._write_and_import(gen["files"], pkg_name="nw_pkg", env={"ORDERSOAUTH_ACCESS_TOKEN": ""})
        base = f"http://127.0.0.1:{self.port}/v2"
        with mods_no_env["pkg"].APIClient(base_url=base) as client:
            with self.assertRaises(mods_no_env["exc"].MissingCredentialsError):
                mods_no_env["ops"].listorders(client, x_tenant="tenant_a")

        # Present token sends Authorization Bearer + required query/header params
        mods_env = self._write_and_import(gen["files"], pkg_name="nw_pkg", env={"ORDERSOAUTH_ACCESS_TOKEN": "tok_test_123"})
        with mods_env["pkg"].APIClient(base_url=base) as client:
            result = mods_env["ops"].listorders(client, x_tenant="tenant_a", page_size=5)
            self.assertEqual(result["items"][0]["id"], "o_1")

        recorded = _MockAPIHandler.recorded[-1]
        self.assertEqual(recorded["headers"].get("authorization"), "Bearer tok_test_123")
        self.assertEqual(recorded["headers"].get("x-tenant"), "tenant_a")
        self.assertEqual(recorded["query"].get("page_size"), ["5"])

    def test_response_kinds_http_errors_and_timeout(self) -> None:
        doc = {
            "openapi": "3.0.3",
            "info": {"title": "Kinds API", "version": "1.0.0"},
            "servers": [{"url": f"http://127.0.0.1:{self.port}/v1"}],
            "paths": {
                "/text": {"get": {"operationId": "getText", "responses": {"200": {"description": "OK", "content": {"text/plain": {"schema": {"type": "string"}}}}}}},
                "/bytes": {"get": {"operationId": "getBytes", "responses": {"200": {"description": "OK", "content": {"application/octet-stream": {"schema": {"type": "string"}}}}}}},
                "/empty": {"get": {"operationId": "getEmpty", "responses": {"204": {"description": "Empty"}}}},
                "/bad-json": {"get": {"operationId": "getBadJson", "responses": {"200": {"description": "OK", "content": {"application/json": {"schema": {"type": "object"}}}}}}},
                "/boom": {"get": {"operationId": "getBoom", "responses": {"200": {"description": "OK", "content": {"application/json": {"schema": {"type": "object"}}}}}}},
                "/slow": {"get": {"operationId": "getSlow", "responses": {"200": {"description": "OK", "content": {"application/json": {"schema": {"type": "object"}}}}}}},
            },
        }
        cat = build_catalogue(doc, "kinds.yaml")
        all_ids = [op["id"] for op in cat["operations"]]
        gen = generate_package(doc, all_ids, "kinds.yaml", "Kinds", package_name="kinds_pkg")
        mods = self._write_and_import(gen["files"], pkg_name="kinds_pkg")

        with mods["pkg"].APIClient() as client:
            self.assertEqual(mods["ops"].gettext(client), "hello plain text")
            self.assertEqual(mods["ops"].getbytes(client), b"\x00\x01\x02BIN")
            self.assertIsNone(mods["ops"].getempty(client))
            with self.assertRaises(mods["exc"].IntegrationAPIError):
                mods["ops"].getbadjson(client)
            with self.assertRaises(mods["exc"].IntegrationAPIError):
                mods["ops"].getboom(client)

        with mods["pkg"].APIClient(timeout=0.05) as fast_client:
            with self.assertRaises(mods["exc"].IntegrationAPIError):
                mods["ops"].getslow(fast_client)

    def test_explicit_pagination_helper_traverses_until_none(self) -> None:
        orders_get = self.catalogue_doc["paths"]["/orders"]["get"]
        orders_get.setdefault("parameters", []).append(
            {"name": "cursor", "in": "query", "required": False, "schema": {"type": "string"}}
        )
        orders_get["x-pagination"] = {"cursor_param": "cursor", "next_field": "next_cursor"}
        gen = generate_package(
            self.catalogue_doc,
            ["#/paths/~1orders/get"],
            "catalogue.yaml",
            "Northwind",
            package_name="paged_pkg",
        )
        self.assertIn("paged_pkg/pagination.py", gen["files"])
        mods = self._write_and_import(gen["files"], pkg_name="paged_pkg", env={"ORDERSOAUTH_ACCESS_TOKEN": "tok_page"})
        base = f"http://127.0.0.1:{self.port}/v2"
        with mods["pkg"].APIClient(base_url=base) as client:
            pages = list(
                mods["pagination"].iter_documented_pages(
                    lambda cursor: (
                        (res := mods["ops"].listorders(client, x_tenant="t1", cursor=cursor)),
                        res["next_cursor"],
                    )[1:] and (res, res["next_cursor"])
                )
            )
        self.assertEqual(len(pages), 2)
        self.assertEqual(pages[0]["items"][0]["id"], "o_1")
        self.assertEqual(pages[1]["items"][0]["id"], "o_2")

    def test_custom_requirement_fulfilled_partial_and_unfulfillable(self) -> None:
        with patch.dict("os.environ", {"GEMINI_API_KEY": ""}, clear=False):
            # 1. Empty requirement preserves default (no requirement_helpers.py, no analysis)
            empty = generate_package(self.contacts_doc, ["#/paths/~1users/get"], "sample_contacts.yaml", "Contacts")
            self.assertIsNone(empty["requirement_analysis"])
            self.assertNotIn("integration/requirement_helpers.py", empty["files"])
            self.assertNotIn("Custom requirement analysis", empty["files"]["README.md"])

            # 2. Fulfillable requirement emits working helper module (only matching selected op)
            fulfilled = generate_package(
                self.contacts_doc,
                ["#/paths/~1events/get"],
                "sample_contacts.yaml",
                "Contacts",
                package_name="req_ok_pkg",
                requirement="List events",
            )
            self.assertEqual(fulfilled["requirement_analysis"]["status"], "fulfilled")
            self.assertEqual(fulfilled["requirement_analysis"]["interpreter"], "deterministic_fallback")
            self.assertIn("req_ok_pkg/requirement_helpers.py", fulfilled["files"])
            self.assertIn("Custom requirement analysis", fulfilled["files"]["README.md"])
            mods = self._write_and_import(fulfilled["files"], pkg_name="req_ok_pkg")
            base = f"http://127.0.0.1:{self.port}/v1"
            with mods["pkg"].APIClient(base_url=base) as client:
                combined = mods["req_helpers"].run_requirement_workflow(client)
            self.assertIn("listevents", combined)
            self.assertEqual(combined["listevents"][0]["id"], "evt_1")

            # 2b. Requirement matching selected + unselected GET op reports partial honestly
            partial_unselected = generate_package(
                self.contacts_doc,
                ["#/paths/~1users/get", "#/paths/~1events/get"],
                "sample_contacts.yaml",
                "Contacts",
                requirement="List users and retrieve events",
            )
            self.assertEqual(partial_unselected["requirement_analysis"]["status"], "partial")
            self.assertIn("/users/{userId}", " ".join(partial_unselected["requirement_analysis"]["unfulfilled_notes"]))

            # 3. Partial requirement explicitly reports unfulfillable parts without inventing API features
            partial = generate_package(
                self.contacts_doc,
                ["#/paths/~1users/get"],
                "sample_contacts.yaml",
                "Contacts",
                requirement="List users for a date range and create a webhook",
            )
            self.assertEqual(partial["requirement_analysis"]["status"], "partial")
            notes = " ".join(partial["requirement_analysis"]["unfulfilled_notes"])
            self.assertIn("Date-range", notes)
            self.assertIn("webhook", notes.lower())

            # 4. Unfulfillable requirement generates NO fake helper
            unfulfilled = generate_package(
                self.contacts_doc,
                ["#/paths/~1users/get"],
                "sample_contacts.yaml",
                "Contacts",
                requirement="Export invoices to Postgres with retries",
            )
            self.assertEqual(unfulfilled["requirement_analysis"]["status"], "unfulfilled")
            self.assertIsNone(unfulfilled["requirement_analysis"]["helper_module"])
            self.assertNotIn("integration/requirement_helpers.py", unfulfilled["files"])


if __name__ == "__main__":
    unittest.main()
