"""Deterministic static validation and explicit proposed-fix tests."""

import asyncio
import json
import unittest
from pathlib import Path

import yaml

from app.codegen import generate_package
from app.main import app
from app.validation import apply_proposed_fix, validate_package

CONTACTS_FIXTURE = Path(__file__).parent / "fixtures" / "sample_contacts.yaml"
CATALOGUE_FIXTURE = Path(__file__).parent / "fixtures" / "catalogue.yaml"


def asgi_post(path: str, payload: dict) -> tuple[int, dict]:
    body = json.dumps(payload).encode("utf-8")
    messages: list[dict] = []
    sent = False

    async def invoke() -> None:
        nonlocal sent
        finished = asyncio.Event()

        async def receive() -> dict:
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            await finished.wait()
            return {"type": "http.disconnect"}

        async def send(message: dict) -> None:
            messages.append(message)
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                finished.set()

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "headers": [(b"host", b"testserver"), (b"content-type", b"application/json")],
            "server": ("testserver", 80),
            "client": ("testclient", 1234),
            "root_path": "",
        }
        await app(scope, receive, send)

    asyncio.run(invoke())
    start = next(m for m in messages if m["type"] == "http.response.start")
    raw = b"".join(m.get("body", b"") for m in messages if m["type"] == "http.response.body")
    return start["status"], json.loads(raw)


class StaticValidationTests(unittest.TestCase):
    def _contacts_files(self, **kwargs) -> dict[str, str]:
        doc = yaml.safe_load(CONTACTS_FIXTURE.read_text(encoding="utf-8"))
        return generate_package(doc, ["#/paths/~1users/get"], "sample_contacts.yaml", "Contacts", **kwargs)["files"]

    def _catalogue_files(self, **kwargs) -> dict[str, str]:
        doc = yaml.safe_load(CATALOGUE_FIXTURE.read_text(encoding="utf-8"))
        return generate_package(doc, ["#/paths/~1orders/get", "#/paths/~1health/get"], "catalogue.yaml", "Northwind", **kwargs)["files"]

    def test_sample_contacts_catches_real_import_error_and_readme_warning_and_fixes_both(self) -> None:
        # Freshly generated packages now pass cleanly (bug fixed at source in codegen.py)
        clean_files = self._contacts_files()
        clean_report = validate_package(clean_files)
        self.assertEqual(clean_report["status"], "passed")
        self.assertEqual(clean_report["summary"]["failed"], 0)
        self.assertEqual(clean_report["summary"]["warning"], 0)
        self.assertEqual(clean_report["summary"]["not_run"], 2)

        # Synthetic regression test for legacy duplicated .operations. relative import & indented README snippet
        files = dict(clean_files)
        files["integration/operations/__init__.py"] = files["integration/operations/__init__.py"].replace("from .", "from .operations.", 1)
        files["README.md"] = files["README.md"].replace("from integration.operations import", "    from integration.operations import", 1)
        original_readme = files["README.md"]
        original_init = files["integration/operations/__init__.py"]
        report = validate_package(files)
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["summary"]["failed"], 1)
        self.assertEqual(report["summary"]["warning"], 1)
        self.assertEqual(report["summary"]["not_run"], 2)

        import_issue = next(i for i in report["issues"] if i["severity"] == "error")
        self.assertEqual(import_issue["file"], "integration/operations/__init__.py")
        self.assertIsNotNone(import_issue["proposed_fix"])
        step1 = apply_proposed_fix(files, import_issue["proposed_fix"]["id"], import_issue["proposed_fix"]["file"])
        # Original dict must remain immutable
        self.assertEqual(files["integration/operations/__init__.py"], original_init)
        self.assertEqual(step1["validation"]["status"], "warning")
        self.assertEqual(step1["validation"]["summary"]["failed"], 0)

        readme_issue = next(i for i in step1["validation"]["issues"] if i["file"] == "README.md")
        self.assertIsNotNone(readme_issue["proposed_fix"])
        step2 = apply_proposed_fix(step1["files"], readme_issue["proposed_fix"]["id"], "README.md")
        self.assertEqual(files["README.md"], original_readme)
        self.assertNotEqual(step2["files"]["README.md"], original_readme)
        self.assertEqual(step2["validation"]["status"], "passed")
        self.assertEqual(step2["validation"]["summary"]["warning"], 0)
        self.assertEqual(step2["validation"]["summary"]["failed"], 0)
        self.assertEqual(step2["validation"]["summary"]["not_run"], 2)

    def test_catalogue_clean_after_fixes_and_custom_package_supported(self) -> None:
        files = self._catalogue_files(package_name="nw_api")
        report = validate_package(files)
        self.assertEqual(report["status"], "passed")
        self.assertIn("from nw_api.operations import", files["README.md"])
        self.assertEqual(report["summary"]["not_run"], 2)

    def test_omitted_readme_and_env_report_truthful_statuses(self) -> None:
        files = self._contacts_files(include_readme=False, include_env_example=False)
        report = validate_package(files)
        checks_by_id = {check["id"]: check for check in report["checks"]}
        self.assertEqual(checks_by_id["readme_snippet"]["status"], "not_run")
        self.assertEqual(checks_by_id["config_env"]["status"], "warning")
        self.assertEqual(checks_by_id["runtime_contract_tests"]["status"], "not_run")

    def test_syntax_error_and_broken_import_produce_failures(self) -> None:
        files = self._contacts_files(include_readme=False)
        files["integration/client.py"] = "def broken(:\n    pass\n"
        files["integration/operations/bad_op.py"] = "OPERATION_SOURCE = '#/paths/~1x/get'\nfrom ..nonexistent import foo\n"
        report = validate_package(files)
        self.assertEqual(report["status"], "failed")
        self.assertGreaterEqual(report["summary"]["failed"], 2)
        issue_files = {issue["file"] for issue in report["issues"] if issue["severity"] == "error"}
        self.assertIn("integration/client.py", issue_files)
        self.assertIn("integration/operations/bad_op.py", issue_files)

    def test_secret_exposure_detected_and_env_value_fixable(self) -> None:
        files = self._contacts_files(include_readme=False)
        files[".env.example"] = "API_BASE_URL=https://api.example.com\nAPI_TOKEN=super-secret-value\n"
        files["integration/config.py"] += '\nLEAK = "sk-1234567890123456789012345"\n'
        report = validate_package(files)
        self.assertEqual(report["status"], "failed")
        env_issue = next(i for i in report["issues"] if i["file"] == ".env.example")
        self.assertIsNotNone(env_issue["proposed_fix"])
        applied = apply_proposed_fix(files, env_issue["proposed_fix"]["id"], ".env.example")
        self.assertIn("API_TOKEN=", applied["files"][".env.example"])
        self.assertNotIn("super-secret-value", applied["files"][".env.example"])

    def test_execution_policy_detects_subprocess_and_non_get(self) -> None:
        files = self._contacts_files(include_readme=False)
        files["integration/operations/write_op.py"] = (
            "OPERATION_SOURCE = '#/paths/~1items/post'\n"
            "import subprocess\n"
            "def create(client):\n"
            "    return client.request('POST', '/items', params={}, headers={})\n"
        )
        report = validate_package(files)
        self.assertEqual(report["status"], "failed")
        messages = " ".join(i["message"] for i in report["issues"])
        self.assertIn("subprocess", messages)
        self.assertIn("POST", messages)

    def test_missing_requirements_warning_has_proposed_fix(self) -> None:
        files = self._contacts_files(include_readme=False)
        del files["requirements.txt"]
        report = validate_package(files)
        dep_issue = next(i for i in report["issues"] if i["check_id"] == "dependencies")
        applied = apply_proposed_fix(files, dep_issue["proposed_fix"]["id"], "requirements.txt")
        self.assertIn("requirements.txt", applied["files"])
        dep_check = next(c for c in applied["validation"]["checks"] if c["id"] == "dependencies")
        self.assertEqual(dep_check["status"], "passed")

    def test_validation_and_apply_fix_endpoints_reject_unknown_fix(self) -> None:
        files = self._contacts_files()
        # Inject a legacy indented README snippet so we verify apply-fix over HTTP endpoint
        files["README.md"] = files["README.md"].replace("from integration.operations import", "    from integration.operations import", 1)
        status, report = asgi_post("/api/validation", {"files": files})
        self.assertEqual(status, 200)
        self.assertEqual(report["status"], "warning")

        bad_status, _ = asgi_post("/api/validation/apply-fix", {
            "files": files,
            "fix_id": "forged-fix-id",
            "file": "README.md",
        })
        self.assertEqual(bad_status, 422)

        fix = next(i for i in report["issues"] if i["file"] == "README.md")["proposed_fix"]
        ok_status, applied = asgi_post("/api/validation/apply-fix", {
            "files": files,
            "fix_id": fix["id"],
            "file": fix["file"],
        })
        self.assertEqual(ok_status, 200)
        readme_check = next(c for c in applied["validation"]["checks"] if c["id"] == "readme_snippet")
        self.assertEqual(readme_check["status"], "passed")


if __name__ == "__main__":
    unittest.main()
