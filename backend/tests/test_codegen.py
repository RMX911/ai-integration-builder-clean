"""Deterministic package generation and archive checks."""

import ast
import asyncio
import io
import json
import unittest
import zipfile
from pathlib import Path

import yaml

from app.codegen import GenerationInputError, generate_package
from app.main import app
from app.openapi_catalogue import build_catalogue
from app.routes.generation import ArchiveRequest, create_archive

FIXTURE = Path(__file__).parent / "fixtures" / "catalogue.yaml"
CONTACTS_FIXTURE = Path(__file__).parent / "fixtures" / "sample_contacts.yaml"


def asgi_request(path: str, body: bytes, extra_headers: dict[str, str] | None = None) -> tuple[int, dict[bytes, bytes], bytes]:
    messages: list[dict] = []
    sent = False
    async def invoke() -> None:
        nonlocal sent
        response_finished = asyncio.Event()
        async def receive() -> dict:
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            await response_finished.wait()
            return {"type": "http.disconnect"}
        async def send(message: dict) -> None:
            messages.append(message)
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                response_finished.set()
        headers = {"host": "testserver", "content-type": "application/json", **(extra_headers or {})}
        scope = {
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
            "scheme": "http", "path": path, "raw_path": path.encode(), "query_string": b"",
            "headers": [(key.encode(), value.encode()) for key, value in headers.items()],
            "server": ("testserver", 80), "client": ("testclient", 1234), "root_path": "",
        }
        await app(scope, receive, send)
    asyncio.run(invoke())
    start = next(message for message in messages if message["type"] == "http.response.start")
    response_body = b"".join(message.get("body", b"") for message in messages if message["type"] == "http.response.body")
    return start["status"], dict(start.get("headers", [])), response_body


class CodeGenerationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.document = yaml.safe_load(FIXTURE.read_text(encoding="utf-8"))
        catalogue = build_catalogue(self.document, "catalogue.yaml")
        self.get_ids = [item["id"] for item in catalogue["operations"] if item["method"] == "GET"]

    def test_only_selected_get_operation_files_are_generated_and_python_parses(self) -> None:
        result = generate_package(self.document, [self.get_ids[1]], "catalogue.yaml", "Northwind")
        operation_files = {name: content for name, content in result["files"].items() if name.startswith("integration/operations/") and name.endswith(".py") and name != "integration/operations/__init__.py"}
        self.assertEqual(len(operation_files), 1)
        self.assertIn("#/paths/~1health/get", next(iter(operation_files.values())))
        self.assertEqual(result["operation_ids"], ["#/paths/~1health/get"])
        for filename, content in result["files"].items():
            if filename.endswith(".py"):
                ast.parse(content, filename=filename)

    def test_sample_contacts_fixture_generates_only_selected_operation_with_source_reference(self) -> None:
        document = yaml.safe_load(CONTACTS_FIXTURE.read_text(encoding="utf-8"))
        result = generate_package(document, ["#/paths/~1users/get"], "sample_contacts.yaml", "Contacts")
        operation_files = {name: content for name, content in result["files"].items() if name.startswith("integration/operations/") and name.endswith(".py") and name != "integration/operations/__init__.py"}
        self.assertEqual(len(operation_files), 1)
        generated = next(iter(operation_files.values()))
        self.assertIn("OPERATION_ID = 'listUsers'", generated)
        self.assertIn("OPERATION_SOURCE = '#/paths/~1users/get'", generated)
        self.assertNotIn("getUserById", "\n".join(operation_files.values()))
        for name, content in result["files"].items():
            if name.endswith(".py"):
                ast.parse(content, filename=name)

    def test_documented_oauth_scaffolding_and_scope_metadata_are_retained(self) -> None:
        result = generate_package(self.document, [self.get_ids[0]], "catalogue.yaml", "Northwind")
        self.assertIn("ordersOAuth", result["files"]["integration/config.py"])
        self.assertIn("ORDERSOAUTH_ACCESS_TOKEN", result["files"][".env.example"])
        self.assertIn("orders:read", result["files"]["README.md"])
        self.assertIn("OAuth token exchange is not implemented", result["files"]["README.md"])

    def test_server_url_credentials_and_query_are_not_copied_into_generated_files(self) -> None:
        self.document["servers"][0]["url"] = "https://user:secret@api.example.test/v2?api_key=not-for-source#fragment"
        result = generate_package(self.document, [self.get_ids[1]], "catalogue.yaml", "Northwind")
        self.assertNotIn("secret", result["files"]["integration/config.py"])
        self.assertNotIn("not-for-source", result["files"][".env.example"])
        self.assertTrue(any("removed from the documented server URL" in warning for warning in result["warnings"]))

    def test_ambiguous_pagination_does_not_create_pagination_behavior(self) -> None:
        result = generate_package(self.document, [self.get_ids[0]], "catalogue.yaml", "Northwind")
        self.assertNotIn("integration/pagination.py", result["files"])
        self.assertTrue(any("no explicit x-pagination mapping" in warning for warning in result["warnings"]))

    def test_explicit_pagination_extension_adds_generic_helper_only_for_selected_operation(self) -> None:
        self.document["paths"]["/health"]["get"]["x-pagination"] = {"requestParameter": "cursor", "responseToken": "next"}
        result = generate_package(self.document, [self.get_ids[1]], "catalogue.yaml", "Northwind")
        self.assertIn("integration/pagination.py", result["files"])
        ast.parse(result["files"]["integration/pagination.py"])

    def test_archive_contains_correct_paths_and_bytes(self) -> None:
        response = create_archive(ArchiveRequest(files={"integration/client.py": "print('ok')\n", "README.md": "Guide"}, archive_name="Northwind / API"))

        async def read_body() -> bytes:
            return b"".join([chunk async for chunk in response.body_iterator])

        archive_bytes = asyncio.run(read_body())
        with zipfile.ZipFile(io.BytesIO(archive_bytes)) as archive:
            self.assertEqual(set(archive.namelist()), {"integration/client.py", "README.md"})
            self.assertEqual(archive.read("integration/client.py"), b"print('ok')\n")
            self.assertEqual(archive.read("README.md"), b"Guide")
        self.assertEqual(response.headers["content-disposition"], 'attachment; filename="Northwind-API.zip"')

    def test_archive_rejects_absolute_and_parent_paths(self) -> None:
        for filename in ("../outside.py", "C:/outside.py", "/outside.py"):
            with self.subTest(filename=filename):
                with self.assertRaises(Exception):
                    create_archive(ArchiveRequest(files={filename: "unsafe"}))

    def test_upload_generation_and_zip_endpoints_work_together(self) -> None:
        upload_status, _, upload_body = asgi_request("/api/specs/upload", CONTACTS_FIXTURE.read_bytes(), {"x-file-name": "sample_contacts.yaml", "content-type": "application/yaml"})
        self.assertEqual(upload_status, 200)
        upload_data = json.loads(upload_body)
        self.assertIn("source_document", upload_data)
        generate_status, _, generate_body = asgi_request("/api/generation", json.dumps({
            "document": upload_data["source_document"],
            "selected_operation_ids": ["#/paths/~1health/get"],
            "filename": "sample_contacts.yaml",
            "project_name": "Sample Contacts",
        }).encode())
        self.assertEqual(generate_status, 200, generate_body.decode())
        package = json.loads(generate_body)
        self.assertEqual(package["operation_ids"], ["#/paths/~1health/get"])
        archive_status, _, archive_body = asgi_request("/api/generation/archive", json.dumps({"files": package["files"], "archive_name": "Northwind"}).encode())
        self.assertEqual(archive_status, 200)
        self.assertEqual(archive_body[:4], b"PK\x03\x04", archive_body[:80])
        with zipfile.ZipFile(io.BytesIO(archive_body)) as archive:
            self.assertIn("README.md", archive.namelist())
            self.assertIn("integration/client.py", archive.namelist())
            self.assertTrue(any(path.startswith("integration/operations/") and path.endswith(".py") for path in archive.namelist()))

    def test_default_options_match_legacy_output_and_report_defaults(self) -> None:
        result = generate_package(self.document, [self.get_ids[1]], "catalogue.yaml", "Northwind")
        self.assertIn("README.md", result["files"])
        self.assertIn(".env.example", result["files"])
        self.assertIn("integration/client.py", result["files"])
        self.assertIn('TIMEOUT_SECONDS = float(os.getenv("API_TIMEOUT_SECONDS", "30"))', result["files"]["integration/config.py"])
        self.assertIn("API_TIMEOUT_SECONDS=30", result["files"][".env.example"])
        self.assertEqual(result["options"], {
            "include_readme": True,
            "include_env_example": True,
            "package_name": "integration",
            "timeout_seconds": 30,
        })

    def test_additive_generation_options_modify_output(self) -> None:
        document = yaml.safe_load(CONTACTS_FIXTURE.read_text(encoding="utf-8"))
        result = generate_package(
            document,
            ["#/paths/~1users/get"],
            "sample_contacts.yaml",
            "Contacts",
            include_readme=False,
            include_env_example=False,
            package_name="contacts_sync",
            timeout_seconds=45,
        )
        self.assertNotIn("README.md", result["files"])
        self.assertNotIn(".env.example", result["files"])
        self.assertIn("contacts_sync/__init__.py", result["files"])
        self.assertIn("contacts_sync/client.py", result["files"])
        self.assertIn('logging.getLogger("generated_contacts_sync")', result["files"]["contacts_sync/client.py"])
        self.assertIn('TIMEOUT_SECONDS = float(os.getenv("API_TIMEOUT_SECONDS", "45"))', result["files"]["contacts_sync/config.py"])
        self.assertFalse(any(path.startswith("integration/") for path in result["files"]))
        for name, content in result["files"].items():
            if name.endswith(".py"):
                ast.parse(content, filename=name)
        self.assertEqual(result["options"], {
            "include_readme": False,
            "include_env_example": False,
            "package_name": "contacts_sync",
            "timeout_seconds": 45,
        })

    def test_custom_package_name_and_timeout_update_readme_and_env(self) -> None:
        result = generate_package(
            self.document,
            [self.get_ids[1]],
            "catalogue.yaml",
            "Northwind",
            package_name="northwind_api",
            timeout_seconds=60,
        )
        self.assertIn("from northwind_api import APIClient", result["files"]["README.md"])
        self.assertIn("from northwind_api.operations import", result["files"]["README.md"])
        self.assertIn("API_TIMEOUT_SECONDS=60", result["files"][".env.example"])
        self.assertIn('TIMEOUT_SECONDS = float(os.getenv("API_TIMEOUT_SECONDS", "60"))', result["files"]["northwind_api/config.py"])

    def test_invalid_package_name_and_timeout_are_rejected(self) -> None:
        for bad_name in ("", "123api", "my-pkg", "a/b", "pkg.sub", "class", "UpperCase", "__init__"):
            with self.subTest(package_name=bad_name):
                with self.assertRaises(GenerationInputError):
                    generate_package(self.document, [self.get_ids[1]], "catalogue.yaml", "Northwind", package_name=bad_name)
        for bad_timeout in (0, 4, 121, True):
            with self.subTest(timeout_seconds=bad_timeout):
                with self.assertRaises(GenerationInputError):
                    generate_package(self.document, [self.get_ids[1]], "catalogue.yaml", "Northwind", timeout_seconds=bad_timeout)

    def test_generation_endpoint_accepts_additive_options_and_validates_timeout(self) -> None:
        upload_status, _, upload_body = asgi_request("/api/specs/upload", CONTACTS_FIXTURE.read_bytes(), {"x-file-name": "sample_contacts.yaml", "content-type": "application/yaml"})
        self.assertEqual(upload_status, 200)
        doc = json.loads(upload_body)["source_document"]
        ok_status, _, ok_body = asgi_request("/api/generation", json.dumps({
            "document": doc,
            "selected_operation_ids": ["#/paths/~1health/get"],
            "filename": "sample_contacts.yaml",
            "project_name": "Sample Contacts",
            "include_readme": False,
            "include_env_example": True,
            "package_name": "sample_pkg",
            "timeout_seconds": 15,
        }).encode())
        self.assertEqual(ok_status, 200, ok_body.decode())
        payload = json.loads(ok_body)
        self.assertNotIn("README.md", payload["files"])
        self.assertIn(".env.example", payload["files"])
        self.assertIn("API_TIMEOUT_SECONDS=15", payload["files"][".env.example"])
        self.assertIn("sample_pkg/client.py", payload["files"])

        bad_status, _, _ = asgi_request("/api/generation", json.dumps({
            "document": doc,
            "selected_operation_ids": ["#/paths/~1health/get"],
            "timeout_seconds": 999,
        }).encode())
        self.assertEqual(bad_status, 422)


if __name__ == "__main__":
    unittest.main()
