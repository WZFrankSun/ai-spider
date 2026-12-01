import unittest

from fastapi.testclient import TestClient

from app.monitoring.api.routes import create_demo_app


class ApiResponseProtocolTests(unittest.TestCase):
    def test_list_response_and_schema(self):
        with TestClient(create_demo_app()) as client:
            response = client.get("/api/products")
            self.assertTrue(response.json()["success"])
            self.assertIsInstance(response.json()["data"], list)
            operation = client.get("/openapi.json").json()["paths"]["/api/products"]["get"]
            schema = operation["responses"]["200"]["content"]["application/json"]["schema"]
            self.assertIn("$ref", schema)

    def test_unknown_route_and_invalid_input(self):
        with TestClient(create_demo_app()) as client:
            missing = client.get("/api/nonexistent")
            invalid = client.post("/api/products", json={})
            self.assertEqual(missing.status_code, 404)
            self.assertEqual(missing.json()["error"]["code"], "NOT_FOUND")
            self.assertEqual(invalid.status_code, 422)
            self.assertEqual(invalid.json()["error"]["code"], "VALIDATION_ERROR")

    def test_unexpected_error_is_json_and_hides_internal_message(self):
        app = create_demo_app()

        @app.get("/api/test-error")
        def unexpected_error():
            raise RuntimeError("private diagnostic information")

        with TestClient(app, raise_server_exceptions=False) as client:
            response = client.get("/api/test-error")
            self.assertEqual(response.status_code, 500)
            self.assertEqual(response.json()["error"]["code"], "INTERNAL_ERROR")
            self.assertNotIn("private diagnostic information", response.text)
