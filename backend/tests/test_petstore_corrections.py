"""Offline regression tests for Petstore generated-code correctness.

Strictly offline — uses a local loopback ThreadingHTTPServer only; zero live API calls.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import py_compile
import sys
import tempfile
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import patch

from app.codegen import generate_package
from app.validation import validate_package
from test_generated_package_validity import _install_httpx_stdlib_shim

PETSTORE_FIXTURE = Path(__file__).parent / "fixtures" / "petstore_subset.json"
SELECTED_OPS = [
    "#/paths/~1pet~1{petId}/get",
    "#/paths/~1user~1login/get",
    "#/paths/~1user~1logout/get",
    "#/paths/~1user~1{username}/get",
]
REAL_HTTPX_AVAILABLE = importlib.util.find_spec("httpx") is not None


class _PetstoreMockHandler(BaseHTTPRequestHandler):
    recorded: list[dict[str, Any]] = []

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        self.__class__.recorded.append({
            "path": parsed.path,
            "query": urllib.parse.parse_qs(parsed.query),
            "headers": {k.lower(): v for k, v in self.headers.items()},
        })
        if parsed.path == "/api/v3/pet/42":
            self._send(200, json.dumps({"id": 42, "name": "Doggie"}).encode(), "application/json")
        elif parsed.path == "/api/v3/pet/999":
            self._send(404, b'{"message":"not in store"}', "application/json")
        elif parsed.path == "/api/v3/pet/0":
            self._send(400, b'{"message":"bad pet id"}', "application/json")
        elif parsed.path == "/api/v3/pet/77":
            self._send(200, b"<Pet><id>77</id></Pet>", "application/xml")
        elif parsed.path == "/api/v3/user/login":
            self._send(200, json.dumps("logged in user session:123").encode(), "application/json")
        elif parsed.path == "/api/v3/user/logout":
            self._send(200, b"", "text/plain")
        elif parsed.path == "/api/v3/user/alice":
            self._send(200, json.dumps({"id": 1, "username": "alice"}).encode(), "application/json")
        elif parsed.path == "/api/v3/user/nobody":
            self._send(404, b"missing user", "text/plain")
        else:
            self._send(404, b"unknown", "text/plain")

    def _send(self, code: int, body: bytes, content_type: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class PetstoreCorrectionsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _PetstoreMockHandler)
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
        _PetstoreMockHandler.recorded.clear()
        self.doc = json.loads(PETSTORE_FIXTURE.read_text(encoding="utf-8"))
        self.tmp_dirs: list[tempfile.TemporaryDirectory[str]] = []

    def tearDown(self) -> None:
        for td in self.tmp_dirs:
            td.cleanup()

    def _import_package(self, files: dict[str, str], pkg_name: str, env: dict[str, str] | None = None) -> dict[str, Any]:
        td = tempfile.TemporaryDirectory()
        self.tmp_dirs.append(td)
        root = Path(td.name)
        for rel, content in files.items():
            dest = root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(content, encoding="utf-8")
            if rel.endswith(".py"):
                py_compile.compile(str(dest), doraise=True)
        for key in list(sys.modules):
            if key == pkg_name or key.startswith(f"{pkg_name}."):
                del sys.modules[key]
        sys.path.insert(0, str(root))
        try:
            with patch.dict("os.environ", env or {}, clear=False):
                return {
                    "pkg": importlib.import_module(pkg_name),
                    "ops": importlib.import_module(f"{pkg_name}.operations"),
                    "cfg": importlib.import_module(f"{pkg_name}.config"),
                    "exc": importlib.import_module(f"{pkg_name}.exceptions"),
                }
        finally:
            sys.path.remove(str(root))

    def test_all_four_operations_and_base_url_resolution(self) -> None:
        # With source_url from URL ingestion -> resolves relative /api/v3 to full origin URL
        with_url = generate_package(
            self.doc,
            SELECTED_OPS,
            "openapi.json",
            "Petstore",
            package_name="pet_url_pkg",
            source_url="https://petstore3.swagger.io/api/v3/openapi.json",
        )
        self.assertEqual(set(with_url["operation_ids"]), set(SELECTED_OPS))
        self.assertIn(
            'BASE_URL = os.getenv("API_BASE_URL", \'https://petstore3.swagger.io/api/v3\')',
            with_url["files"]["pet_url_pkg/config.py"],
        )
        self.assertIn(
            "API_BASE_URL=https://petstore3.swagger.io/api/v3",
            with_url["files"][".env.example"],
        )
        # No relative-server warning when resolved
        self.assertFalse(any("is relative" in w for w in with_url["warnings"]))

        # Without source_url (file upload) -> retains '/api/v3' verbatim and warns honestly (never invents host)
        without_url = generate_package(
            self.doc,
            SELECTED_OPS,
            "petstore.json",
            "Petstore",
            package_name="pet_rel_pkg",
        )
        self.assertIn(
            'BASE_URL = os.getenv("API_BASE_URL", \'/api/v3\')',
            without_url["files"]["pet_rel_pkg/config.py"],
        )
        self.assertTrue(any("is relative" in w for w in without_url["warnings"]))

        # With NO servers documented -> defaults to empty string (never invents URL)
        no_server_doc = {k: v for k, v in self.doc.items() if k != "servers"}
        no_server = generate_package(no_server_doc, SELECTED_OPS, "petstore.json", "Petstore")
        self.assertIn('BASE_URL = os.getenv("API_BASE_URL", \'\')', no_server["files"]["integration/config.py"])

        # Static validation passes cleanly
        report = validate_package(with_url["files"])
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["summary"]["failed"], 0)
        self.assertEqual(report["summary"]["warning"], 0)

    def test_petid_integer_type_accept_header_xml_warning_and_http_errors(self) -> None:
        gen = generate_package(
            self.doc,
            SELECTED_OPS,
            "openapi.json",
            "Petstore",
            package_name="petstore_client",
            source_url="https://petstore3.swagger.io/api/v3/openapi.json",
        )
        # XML limitation explicitly documented in warnings and README
        self.assertTrue(any("application/xml" in w and "JSON" in w for w in gen["warnings"]))
        self.assertIn("application/xml", gen["files"]["README.md"])
        # README usage example passes an integer literal for int64 petId, not a string placeholder
        self.assertIn("getpetbyid(client, 1)", gen["files"]["README.md"])
        self.assertNotIn('getpetbyid(client, "<documented-value>")', gen["files"]["README.md"])

        # Pet ID signature uses int, not str
        pet_file = next(
            content for path, content in gen["files"].items()
            if path.startswith("petstore_client/operations/getpetbyid_")
        )
        self.assertIn("def getpetbyid(client: APIClient, petid: int)", pet_file)
        self.assertIn("accept='application/json'", pet_file)
        self.assertIn("400: 'Invalid ID supplied'", pet_file)
        self.assertIn("404: 'Pet not found'", pet_file)

        # Env override works and API key scaffolding attaches header
        mods = self._import_package(
            gen["files"],
            "petstore_client",
            env={
                "API_BASE_URL": f"http://127.0.0.1:{self.port}/api/v3",
                "API_KEY_API_KEY": "special-key-test",
            },
        )
        self.assertEqual(mods["cfg"].BASE_URL, f"http://127.0.0.1:{self.port}/api/v3")

        with mods["pkg"].APIClient() as client:
            # Rejects string and bool for integer petId
            with self.assertRaises(TypeError):
                mods["ops"].getpetbyid(client, "42")
            with self.assertRaises(TypeError):
                mods["ops"].getpetbyid(client, True)

            # Valid int petId -> sends Accept: application/json + api_key header
            pet = mods["ops"].getpetbyid(client, 42)
            self.assertEqual(pet, {"id": 42, "name": "Doggie"})
            rec = _PetstoreMockHandler.recorded[-1]
            self.assertEqual(rec["headers"].get("accept"), "application/json")
            self.assertEqual(rec["headers"].get("api_key"), "special-key-test")
            self.assertEqual(rec["path"], "/api/v3/pet/42")

            # Unexpected XML response raises clear IntegrationAPIError
            with self.assertRaises(mods["exc"].IntegrationAPIError) as xml_ctx:
                mods["ops"].getpetbyid(client, 77)
            self.assertIn("application/xml", str(xml_ctx.exception))

            # Documented 400 error preserves status code, documented description, and body snippet
            with self.assertRaises(mods["exc"].IntegrationAPIError) as err400:
                mods["ops"].getpetbyid(client, 0)
            self.assertEqual(err400.exception.status_code, 400)
            self.assertEqual(err400.exception.documented_description, "Invalid ID supplied")
            self.assertIn("Invalid ID supplied", str(err400.exception))
            self.assertIn("bad pet id", str(err400.exception))

            # Documented 404 error preserves status code, documented description, and body snippet
            with self.assertRaises(mods["exc"].IntegrationAPIError) as err404:
                mods["ops"].getpetbyid(client, 999)
            self.assertEqual(err404.exception.status_code, 404)
            self.assertEqual(err404.exception.documented_description, "Pet not found")
            self.assertIn("Pet not found", str(err404.exception))
            self.assertIn("not in store", str(err404.exception))

            # Verify all other 3 intentionally selected operations work cleanly
            session = mods["ops"].loginuser(client, username="alice", password="pw")
            self.assertIn("logged in", session)
            self.assertIsNone(mods["ops"].logoutuser(client))
            user = mods["ops"].getuserbyname(client, "alice")
            self.assertEqual(user["username"], "alice")
            with self.assertRaises(mods["exc"].IntegrationAPIError) as user404:
                mods["ops"].getuserbyname(client, "nobody")
            self.assertEqual(user404.exception.status_code, 404)
            self.assertEqual(user404.exception.documented_description, "User not found")


if __name__ == "__main__":
    unittest.main()
