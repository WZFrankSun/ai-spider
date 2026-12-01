import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.monitoring.api.routes import create_monitoring_app
from app.monitoring.runtime_config import load_monitoring_config


ORIGIN = "http://127.0.0.1:8000"
AUTH = {"X-API-Key": "test-key"}
WRITE = "/api/products/DE-001/demo-result"


class ApiAuthTests(unittest.TestCase):
    def test_api_key_and_browser_session(self):
        config = load_monitoring_config({"MONITORING_API_KEY": AUTH["X-API-Key"]})
        with TestClient(create_monitoring_app(monitoring_config=config), base_url=ORIGIN) as client:
            data = {"result": "healthy"}
            self.assertEqual(client.get("/api/products").status_code, 200)
            anonymous = client.post(WRITE, json=data)
            self.assertEqual(anonymous.status_code, 401)
            self.assertEqual(anonymous.json()["error"]["code"], "UNAUTHORIZED")
            self.assertEqual(client.post(WRITE, headers={"X-API-Key": "wrong"}, json=data).status_code, 401)
            self.assertEqual(client.post(WRITE, headers=AUTH, json=data).status_code, 200)

            self.assertEqual(client.post("/api/session", headers={"Origin": ORIGIN}).status_code, 401)
            self.assertEqual(client.post("/api/session", headers={**AUTH, "Origin": ORIGIN + ".bad"}).status_code, 403)
            with patch("time.time", return_value=2_000_000_000) as clock:
                session = client.post("/api/session", headers={**AUTH, "Origin": ORIGIN})
                self.assertEqual(session.status_code, 200)
                self.assertIn("HttpOnly", session.headers["set-cookie"])
                self.assertIn("SameSite=strict", session.headers["set-cookie"])
                self.assertEqual(client.post(WRITE, headers={"Origin": ORIGIN}, json=data).status_code, 200)
                self.assertEqual(client.post(WRITE, headers={"Origin": ORIGIN + ".bad"}, json=data).status_code, 401)
                clock.return_value += 8 * 3600 + 1
                self.assertEqual(client.post(WRITE, headers={"Origin": ORIGIN}, json=data).status_code, 401)
            client.cookies.set("monitor_session", "invalid", domain="127.0.0.1", path="/api")
            self.assertEqual(client.post(WRITE, headers={"Origin": ORIGIN}, json=data).status_code, 401)

    def test_empty_key_keeps_local_workflow(self):
        with TestClient(create_monitoring_app(), base_url=ORIGIN) as client:
            self.assertEqual(client.post(WRITE, json={"result": "healthy"}).status_code, 200)
