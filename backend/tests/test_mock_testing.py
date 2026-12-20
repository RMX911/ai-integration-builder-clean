"""Unit and ASGI tests for deterministic fixture-based mock testing."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

import yaml

from app.mock_testing import run_mock_test
from test_validation import asgi_post

FIXTURES = Path(__file__).parent / "fixtures"


class MockTestingTests(unittest.TestCase):
    def setUp(self) -> None:
        raw_contacts = (FIXTURES / "sample_contacts.yaml").read_bytes()
        import yaml

        self.contacts_spec = yaml.safe_load(raw_contacts)
        raw_catalogue = (FIXTURES / "catalogue.yaml").read_bytes()
        self.catalogue_spec = yaml.safe_load(raw_catalogue)

    def test_schema_fixture_list_users_passes(self) -> None:
        result = run_mock_test(
            source_specification=self.contacts_spec,
            operation_id="listusers",
            method="GET",
            path="/users",
            scenario="schema_200",
        )
        self.assertTrue(result["is_simulated"])
        self.assertFalse(result["executed_python"])
        self.assertFalse(result["live_network_call"])
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["status_code"], 200)
        self.assertIn("_notice", result["response"]["body"])
        self.assertIn("data", result["response"]["body"])
        self.assertIsInstance(result["response"]["body"]["data"], list)

    def test_path_parameter_substitution_and_empty_error(self) -> None:
        ok = run_mock_test(
            source_specification=self.contacts_spec,
            operation_id="getuserbyid",
            method="GET",
            path="/users/{userId}",
            params={"userId": "usr_42"},
        )
        self.assertEqual(ok["status"], "passed")
        self.assertEqual(ok["request"]["path"], "/users/usr_42")

        missing = run_mock_test(
            source_specification=self.contacts_spec,
            operation_id="getuserbyid",
            method="GET",
            path="/users/{userId}",
            params={"userId": ""},
        )
        self.assertEqual(missing["status"], "failed")
        self.assertEqual(missing["status_code"], 400)
        self.assertEqual(missing["issues"][0]["code"], "missing_path_parameter")

    def test_custom_json_valid_mismatch_and_invalid(self) -> None:
        valid = run_mock_test(
            source_specification=self.contacts_spec,
            operation_id="getuserbyid",
            method="GET",
            path="/users/{userId}",
            scenario="custom_json",
            params={"userId": "u1"},
            custom_json=json.dumps({"id": "u1", "name": "Ada"}),
        )
        self.assertEqual(valid["status"], "passed")

        mismatch = run_mock_test(
            source_specification=self.contacts_spec,
            operation_id="getuserbyid",
            method="GET",
            path="/users/{userId}",
            scenario="custom_json",
            params={"userId": "u1"},
            custom_json=json.dumps({"id": 123, "name": "Ada"}),
        )
        self.assertEqual(mismatch["status"], "warning")
        self.assertTrue(any(i["code"] == "schema_type_mismatch" for i in mismatch["issues"]))

        invalid = run_mock_test(
            source_specification=self.contacts_spec,
            operation_id="getuserbyid",
            method="GET",
            path="/users/{userId}",
            scenario="custom_json",
            params={"userId": "u1"},
            custom_json="{not json",
        )
        self.assertEqual(invalid["status"], "failed")
        self.assertEqual(invalid["issues"][0]["code"], "invalid_fixture_json")

    def test_simulated_error_scenarios_and_redacted_auth(self) -> None:
        err401 = run_mock_test(
            source_specification=self.catalogue_spec,
            operation_id="listorders",
            method="GET",
            path="/orders",
            scenario="error_401",
        )
        self.assertEqual(err401["status"], "failed")
        self.assertEqual(err401["status_code"], 401)
        headers = err401["request"]["headers"]
        self.assertTrue(any("[REDACTED]" in v for v in headers.values()))

        err404 = run_mock_test(
            source_specification=self.contacts_spec,
            operation_id="getuserbyid",
            method="GET",
            path="/users/{userId}",
            scenario="error_404",
            params={"userId": "missing_99"},
        )
        self.assertEqual(err404["status"], "failed")
        self.assertEqual(err404["status_code"], 404)
        self.assertIn("missing_99", err404["request"]["path"])

        err500 = run_mock_test(
            source_specification=self.contacts_spec,
            operation_id="health",
            method="GET",
            path="/health",
            scenario="error_500",
        )
        self.assertEqual(err500["status"], "failed")
        self.assertEqual(err500["status_code"], 500)

    def test_rejects_non_get_and_unknown_scenario(self) -> None:
        with self.assertRaises(ValueError):
            run_mock_test(
                source_specification=self.catalogue_spec,
                operation_id="createitem",
                method="POST",
                path="/items",
            )
        with self.assertRaises(ValueError):
            run_mock_test(
                source_specification=self.contacts_spec,
                operation_id="listusers",
                method="GET",
                path="/users",
                scenario="live_call",
            )

    def test_endpoint_post_mock_tests_run(self) -> None:
        status, body = asgi_post(
            "/api/mock-tests/run",
            {
                "source_specification": self.contacts_spec,
                "operation_id": "listEvents",
                "method": "GET",
                "path": "/events",
                "scenario": "schema_200",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "passed")
        self.assertTrue(body["is_simulated"])
        self.assertIsInstance(body["response"]["body"]["data"], list)

    def test_no_schema_warns_truthfully(self) -> None:
        spec = {
            "openapi": "3.0.3",
            "info": {"title": "Minimal", "version": "1.0.0"},
            "paths": {"/ping": {"get": {"responses": {"200": {"description": "OK"}}}}},
        }
        result = run_mock_test(
            source_specification=spec,
            operation_id="ping",
            method="GET",
            path="/ping",
            scenario="schema_200",
        )
        self.assertEqual(result["status"], "warning")
        self.assertTrue(any(i["code"] == "no_response_schema" for i in result["issues"]))


if __name__ == "__main__":
    unittest.main()
