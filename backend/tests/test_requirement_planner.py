"""Mocked unit tests for Gemini requirement interpretation and deterministic fallback."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from app.codegen import _analyze_requirement, _requirement_helper_source, generate_package
from app.requirement_planner import plan_requirement

FIXTURES = Path(__file__).resolve().parent / "fixtures"


class FakeAPIError(Exception):
    def __init__(self, message: str, code: int) -> None:
        super().__init__(message)
        self.code = code


class RequirementPlannerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.contacts_doc = yaml.safe_load((FIXTURES / "sample_contacts.yaml").read_text(encoding="utf-8"))
        self.catalogue_doc = yaml.safe_load((FIXTURES / "catalogue.yaml").read_text(encoding="utf-8"))
        self.all_ops = [
            ("/users", "get", {"operationId": "listUsers", "summary": "List users", "tags": ["users"], "parameters": []}, "#/paths/~1users/get"),
            ("/users/{userId}", "get", {"operationId": "getUserById", "summary": "Get user", "tags": ["users"], "parameters": [{"name": "userId", "in": "path", "required": True, "schema": {"type": "string"}}]}, "#/paths/~1users~1{userId}/get"),
            ("/events", "get", {"operationId": "listEvents", "summary": "List events", "tags": ["events"], "parameters": []}, "#/paths/~1events/get"),
            ("/webhooks", "post", {"operationId": "createWebhook", "summary": "Create webhook", "tags": ["webhooks"], "parameters": []}, "#/paths/~1webhooks/post"),
        ]
        # Attach _source_reference as codegen does
        selected_users_op = {**self.all_ops[0][2], "_source_reference": self.all_ops[0][3]}
        selected_events_op = {**self.all_ops[2][2], "_source_reference": self.all_ops[2][3]}
        self.selected_ops = [
            ("/users", "get", selected_users_op, []),
            ("/events", "get", selected_events_op, []),
        ]
        self.fn_map = {
            "#/paths/~1users/get": ("listusers", "users"),
            "#/paths/~1events/get": ("listevents", "events"),
        }

    def test_empty_requirement_returns_none_without_calling_llm(self) -> None:
        called = False

        def fail_if_called(*_args):
            nonlocal called
            called = True
            raise AssertionError("LLM must not be called for empty requirement")

        result = plan_requirement(
            "   ",
            self.all_ops,
            self.selected_ops,
            self.fn_map,
            False,
            _analyze_requirement,
            llm_caller=fail_if_called,
        )
        self.assertIsNone(result)
        self.assertFalse(called)

    def test_missing_api_key_falls_back_without_sdk_call(self) -> None:
        with patch.dict("os.environ", {"GEMINI_API_KEY": ""}, clear=False):
            with patch("app.requirement_planner._default_gemini_call") as sdk_mock:
                result = plan_requirement(
                    "List events",
                    self.all_ops,
                    self.selected_ops,
                    self.fn_map,
                    False,
                    _analyze_requirement,
                )
        sdk_mock.assert_not_called()
        assert result is not None
        self.assertEqual(result["interpreter"], "deterministic_fallback")
        self.assertEqual(result["status"], "fulfilled")
        self.assertIn("GEMINI_API_KEY is not configured", result["fallback_reason"])

    def test_valid_gemini_response_and_prompt_sanitization(self) -> None:
        captured_prompts: list[str] = []

        def fake_caller(prompt: str, model: str, _key: str, _timeout_ms: int) -> str:
            captured_prompts.append(prompt)
            self.assertEqual(model, "gemini-3.5-flash-lite")
            return json.dumps({
                "requested_capabilities": ["list events", "create webhook"],
                "matched_operation_ids": ["#/paths/~1events/get"],
                "required_parameters": [],
                "filters": [],
                "unsupported_capabilities": ["Creating webhooks is not supported in the read-only GET MVP."],
                "missing_information": ["No date-range query parameter is documented on GET /events."],
                "confidence": "high",
            })

        with patch.dict(
            "os.environ",
            {"GEMINI_API_KEY": "super-secret-do-not-leak-value", "GEMINI_MODEL": "gemini-3.5-flash-lite"},
            clear=False,
        ):
            result = plan_requirement(
                "List events for a date range and create a webhook",
                self.all_ops,
                self.selected_ops,
                self.fn_map,
                False,
                _analyze_requirement,
                llm_caller=fake_caller,
            )

        assert result is not None
        self.assertEqual(result["interpreter"], "gemini")
        self.assertEqual(result["interpreter_model"], "gemini-3.5-flash-lite")
        self.assertEqual(result["confidence"], "high")
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["rejected_invalid_operations"], [])
        self.assertEqual(result["rejected_invalid_parameters"], [])
        self.assertEqual(len(result["matched_selected_operations"]), 1)
        self.assertEqual(result["matched_selected_operations"][0]["function_name"], "listevents")
        self.assertEqual(len(result["missing_information"]), 1)

        # Prompt must never leak credentials, env values, or raw server URLs
        self.assertEqual(len(captured_prompts), 1)
        prompt_text = captured_prompts[0]
        self.assertNotIn("super-secret-do-not-leak-value", prompt_text)
        self.assertNotIn("GEMINI_API_KEY", prompt_text)
        parsed_prompt = json.loads(prompt_text)
        self.assertNotIn("servers", parsed_prompt)
        self.assertNotIn("securitySchemes", parsed_prompt)

    def test_rejects_invented_operation_ids_and_invalid_parameters(self) -> None:
        def fake_caller(_prompt: str, _model: str, _key: str, _timeout_ms: int) -> str:
            return json.dumps({
                "requested_capabilities": ["fetch users"],
                "matched_operation_ids": [
                    "#/paths/~1users/get",
                    "#/paths/~1invented~1billing/get",
                ],
                "required_parameters": [
                    {"source_reference": "#/paths/~1users/get", "name": "fake_token", "location": "header", "reason": "hallucinated"},
                    {"source_reference": "#/paths/~1users~1{userId}/get", "name": "userId", "location": "path", "reason": "real"},
                ],
                "filters": [
                    {"source_reference": "#/paths/~1users/get", "name": "since_date", "location": "query", "reason": "hallucinated filter"},
                ],
                "unsupported_capabilities": [],
                "missing_information": [],
                "confidence": "medium",
            })

        with patch.dict("os.environ", {"GEMINI_API_KEY": "dummy"}, clear=False):
            result = plan_requirement(
                "Fetch users since yesterday",
                self.all_ops,
                self.selected_ops,
                self.fn_map,
                False,
                _analyze_requirement,
                llm_caller=fake_caller,
            )

        assert result is not None
        self.assertEqual(result["interpreter"], "gemini")
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["rejected_invalid_operations"], ["#/paths/~1invented~1billing/get"])
        self.assertEqual(len(result["rejected_invalid_parameters"]), 2)
        self.assertEqual(
            [item["source_reference"] for item in result["matched_selected_operations"]],
            ["#/paths/~1users/get"],
        )
        self.assertEqual(result["filters"], [])
        self.assertEqual(len(result["matched_parameters"]), 1)
        self.assertEqual(result["matched_parameters"][0]["name"], "userId")

        # Verify rejected op never enters generated helper module
        helper = _requirement_helper_source(
            "integration",
            result,
            {"#/paths/~1users/get": ("/users", "get", self.selected_ops[0][2])},
            self.contacts_doc,
        )
        self.assertIn("listusers", helper)
        self.assertNotIn("billing", helper)
        self.assertNotIn("fake_token", helper)

    def test_malformed_json_and_schema_error_fall_back(self) -> None:
        bad_payloads = [
            "not json at all {{{",
            json.dumps({"confidence": "certain", "matched_operation_ids": "should-be-a-list"}),
        ]
        for payload in bad_payloads:
            with patch.dict("os.environ", {"GEMINI_API_KEY": "dummy"}, clear=False):
                result = plan_requirement(
                    "List events",
                    self.all_ops,
                    self.selected_ops,
                    self.fn_map,
                    False,
                    _analyze_requirement,
                    llm_caller=lambda *_args, p=payload: p,
                )
            assert result is not None
            self.assertEqual(result["interpreter"], "deterministic_fallback")
            self.assertEqual(result["status"], "fulfilled")
            self.assertIn("invalid or non-conforming JSON", result["fallback_reason"])

    def test_rate_limit_retries_bounded_then_falls_back(self) -> None:
        attempts = 0

        def rate_limited(*_args) -> str:
            nonlocal attempts
            attempts += 1
            raise FakeAPIError("429 RESOURCE_EXHAUSTED quota exceeded", code=429)

        with patch("app.requirement_planner.time.sleep") as sleep_mock:
            with patch.dict("os.environ", {"GEMINI_API_KEY": "dummy"}, clear=False):
                result = plan_requirement(
                    "List events",
                    self.all_ops,
                    self.selected_ops,
                    self.fn_map,
                    False,
                    _analyze_requirement,
                    llm_caller=rate_limited,
                )

        self.assertEqual(attempts, 2)
        sleep_mock.assert_called_once()
        assert result is not None
        self.assertEqual(result["interpreter"], "deterministic_fallback")
        self.assertIn("429", result["fallback_reason"])

    def test_auth_error_does_not_retry_and_hides_secret(self) -> None:
        attempts = 0
        secret = "AIzaFAKEKEY_NEVER_SHOW_IN_ERROR_999"

        def auth_failed(*_args) -> str:
            nonlocal attempts
            attempts += 1
            raise FakeAPIError(f"API key invalid: {secret}", code=401)

        with patch("app.requirement_planner.time.sleep") as sleep_mock:
            with patch.dict("os.environ", {"GEMINI_API_KEY": secret}, clear=False):
                result = plan_requirement(
                    "List users",
                    self.all_ops,
                    self.selected_ops,
                    self.fn_map,
                    False,
                    _analyze_requirement,
                    llm_caller=auth_failed,
                )

        self.assertEqual(attempts, 1)
        sleep_mock.assert_not_called()
        assert result is not None
        self.assertEqual(result["interpreter"], "deterministic_fallback")
        self.assertNotIn(secret, result["fallback_reason"])
        self.assertIn("authentication failed", result["fallback_reason"].lower())

    def test_timeout_falls_back_cleanly(self) -> None:
        def timed_out(*_args) -> str:
            raise TimeoutError("request timed out after 15s")

        with patch("app.requirement_planner.time.sleep"):
            with patch.dict("os.environ", {"GEMINI_API_KEY": "dummy"}, clear=False):
                result = plan_requirement(
                    "List users",
                    self.all_ops,
                    self.selected_ops,
                    self.fn_map,
                    False,
                    _analyze_requirement,
                    llm_caller=timed_out,
                )

        assert result is not None
        self.assertEqual(result["interpreter"], "deterministic_fallback")
        self.assertIn("timed out", result["fallback_reason"].lower())

    def test_codegen_integrates_gemini_plan_and_types_int_param(self) -> None:
        pet_doc = {
            "openapi": "3.0.3",
            "info": {"title": "Pet Mini", "version": "1.0.0"},
            "servers": [{"url": "https://example.test/api/v3"}],
            "paths": {
                "/pet/{petId}": {
                    "get": {
                        "operationId": "getPetById",
                        "summary": "Find pet by ID",
                        "parameters": [
                            {"name": "petId", "in": "path", "required": True, "schema": {"type": "integer", "format": "int64"}}
                        ],
                        "responses": {"200": {"description": "OK", "content": {"application/json": {"schema": {"type": "object"}}}}},
                    }
                }
            },
        }
        fake_plan = json.dumps({
            "requested_capabilities": ["get pet by ID"],
            "matched_operation_ids": ["#/paths/~1pet~1{petId}/get"],
            "required_parameters": [
                {"source_reference": "#/paths/~1pet~1{petId}/get", "name": "petId", "location": "path", "reason": "ID of pet"}
            ],
            "filters": [],
            "unsupported_capabilities": [],
            "missing_information": [],
            "confidence": "high",
        })
        with patch.dict("os.environ", {"GEMINI_API_KEY": "dummy", "GEMINI_MODEL": "gemini-3.5-flash-lite"}, clear=False):
            with patch("app.requirement_planner._default_gemini_call", return_value=fake_plan):
                gen = generate_package(
                    pet_doc,
                    ["#/paths/~1pet~1{petId}/get"],
                    "pet.yaml",
                    "Pet Mini",
                    requirement="Fetch a pet by its numeric ID",
                )

        self.assertEqual(gen["requirement_analysis"]["interpreter"], "gemini")
        self.assertIn("integration/requirement_helpers.py", gen["files"])
        helper_src = gen["files"]["integration/requirement_helpers.py"]
        self.assertIn("getpetbyid_petid: int", helper_src)
        self.assertIn("Interpreter: Gemini (`gemini-3.5-flash-lite`) (confidence: high)", gen["files"]["README.md"])

    def test_valid_filters_returned_for_documented_query_param(self) -> None:
        def fake_caller(_prompt: str, _model: str, _key: str, _timeout_ms: int) -> str:
            return json.dumps({
                "requested_capabilities": ["list orders filtered by page_size"],
                "matched_operation_ids": ["#/paths/~1orders/get"],
                "required_parameters": [
                    {"source_reference": "#/paths/~1orders/get", "name": "X-Tenant", "location": "header", "reason": "required tenant"}
                ],
                "filters": [
                    {"source_reference": "#/paths/~1orders/get", "name": "page_size", "location": "query", "reason": "limit results"}
                ],
                "unsupported_capabilities": [],
                "missing_information": [],
                "confidence": "high",
            })

        path_item = self.catalogue_doc["paths"]["/orders"]
        raw_orders_op = path_item["get"]
        orders_op = {
            **raw_orders_op,
            "parameters": [*path_item.get("parameters", []), *raw_orders_op.get("parameters", [])],
        }
        all_ops = [("/orders", "get", orders_op, "#/paths/~1orders/get")]
        sel_ops = [("/orders", "get", {**orders_op, "_source_reference": "#/paths/~1orders/get"}, [])]
        fn_map = {"#/paths/~1orders/get": ("listorders", "orders")}
        with patch.dict("os.environ", {"GEMINI_API_KEY": "dummy"}, clear=False):
            result = plan_requirement(
                "List orders for my tenant with a page size limit",
                all_ops,
                sel_ops,
                fn_map,
                False,
                _analyze_requirement,
                llm_caller=fake_caller,
            )

        assert result is not None
        self.assertEqual(result["interpreter"], "gemini")
        self.assertEqual(result["status"], "fulfilled")
        self.assertEqual(len(result["filters"]), 1)
        self.assertEqual(result["filters"][0]["name"], "page_size")
        self.assertEqual(result["filters"][0]["in"], "query")
        self.assertEqual(result["rejected_invalid_parameters"], [])


if __name__ == "__main__":
    unittest.main()
