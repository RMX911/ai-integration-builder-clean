"""Parser and normalization edge cases for uploaded API documents."""

import json
import importlib.util
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from app import openapi_catalogue
from app.openapi_catalogue import SpecInputError, build_catalogue, decode_and_validate

FIXTURE = Path(__file__).parent / "fixtures" / "catalogue.yaml"
HAS_OPENAPI_VALIDATOR = importlib.util.find_spec("openapi_spec_validator") is not None


class OpenApiCatalogueTests(unittest.TestCase):
    def setUp(self) -> None:
        self.yaml_bytes = FIXTURE.read_bytes()

    def test_yaml_catalogue_preserves_documented_details_and_sources(self) -> None:
        document = yaml.safe_load(self.yaml_bytes)
        catalogue = build_catalogue(document, "catalogue.yaml")

        self.assertEqual(catalogue["api"], {
            "title": "Northwind Orders API",
            "description": "Read and create orders for a Northwind account.",
            "version": "2.4.0",
            "documented": {"title": True, "description": True, "version": True},
        })
        self.assertEqual(catalogue["operation_count"], 3)
        self.assertEqual(catalogue["servers"][0]["url"], "https://api.northwind.example/v2")
        self.assertEqual({scope["name"] for scope in catalogue["auth_schemes"][0]["scopes"]},
                         {"orders:read", "orders:write"})

        listing = next(op for op in catalogue["operations"] if op["operation_id"] == "listOrders")
        self.assertEqual(listing["source_reference"], "#/paths/~1orders/get")
        self.assertEqual({param["name"] for param in listing["parameters"]}, {"X-Tenant", "page_size"})
        self.assertTrue(listing["pagination"]["documented"])
        self.assertTrue(any(content["schema"] for response in listing["responses"] for content in response["content"]))

        health = next(op for op in catalogue["operations"] if op["path"] == "/health")
        self.assertEqual(health["pagination"]["status"], "not_documented")
        self.assertIsNone(health["operation_id"])
        self.assertIsNone(health["request_body"])

    @unittest.skipUnless(HAS_OPENAPI_VALIDATOR, "Install backend requirements to test OpenAPI validator integration")
    def test_json_upload_uses_same_normalizer(self) -> None:
        document = yaml.safe_load(self.yaml_bytes)
        content = json.dumps(document).encode()
        parsed = decode_and_validate("catalogue.json", content)
        self.assertEqual(build_catalogue(parsed, "catalogue.json")["operation_count"], 3)

    def test_malformed_yaml_has_actionable_error(self) -> None:
        with self.assertRaisesRegex(SpecInputError, "Could not parse the YAML file"):
            decode_and_validate("broken.yaml", b"openapi: [not valid")

    @unittest.skipUnless(HAS_OPENAPI_VALIDATOR, "Install backend requirements to test OpenAPI validator integration")
    def test_invalid_spec_has_validation_error(self) -> None:
        invalid = b'{"openapi":"3.1.0","info":{"title":"Missing version"},"paths":{}}'
        with self.assertRaisesRegex(SpecInputError, "not a valid OpenAPI or Swagger specification"):
            decode_and_validate("invalid.json", invalid)

    def test_external_refs_are_rejected_before_resolution(self) -> None:
        document = yaml.safe_load(self.yaml_bytes)
        document["paths"]["/orders"]["get"]["responses"]["200"]["$ref"] = "https://example.com/response.yaml"
        with self.assertRaisesRegex(SpecInputError, "External reference"):
            decode_and_validate("external.yaml", yaml.safe_dump(document).encode())

    def test_size_and_extension_limits(self) -> None:
        with self.assertRaisesRegex(SpecInputError, "2 MB upload limit"):
            decode_and_validate("large.json", b" " * (2 * 1024 * 1024 + 1))
        with self.assertRaisesRegex(SpecInputError, "Unsupported file type"):
            decode_and_validate("spec.txt", self.yaml_bytes)

    def test_swagger_2_servers_and_body_are_not_inferred(self) -> None:
        swagger = {
            "swagger": "2.0",
            "info": {"title": "Legacy API", "version": "1"},
            "host": "legacy.example.test",
            "basePath": "/v1",
            "schemes": ["https"],
            "paths": {"/items": {"post": {
                "parameters": [{"in": "body", "name": "item", "required": True,
                                "schema": {"type": "object", "properties": {"name": {"type": "string"}}}}],
                "responses": {"201": {"description": "Created"}},
            }}},
        }
        catalogue = build_catalogue(swagger, "legacy.json")
        operation = catalogue["operations"][0]
        self.assertEqual(catalogue["servers"][0]["url"], "https://legacy.example.test/v1")
        self.assertTrue(operation["request_body"]["required"])
        self.assertEqual(operation["request_body"]["content"][0]["media_type"], None)
        self.assertEqual(catalogue["auth_status"], "not_documented")

    def test_validator_dependency_failure_is_clear(self) -> None:
        with patch.object(openapi_catalogue, "_validate_openapi", side_effect=openapi_catalogue.ValidatorUnavailable("Install the parser")):
            with self.assertRaisesRegex(openapi_catalogue.ValidatorUnavailable, "Install the parser"):
                decode_and_validate("catalogue.yaml", self.yaml_bytes)


if __name__ == "__main__":
    unittest.main()
