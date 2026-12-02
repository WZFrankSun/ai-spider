import unittest
from datetime import datetime, timezone

from fastapi.testclient import TestClient

from app.monitoring.api.routes import MonitoringContainer, create_monitoring_app
from app.monitoring.domain.scan_batches import ScanBatch
from app.monitoring.runtime_config import load_monitoring_config


def pilot_config():
    return load_monitoring_config({
        "MONITORING_WORKBUDDY_ENABLED": "true",
        "MONITORING_WORKBUDDY_ALLOWED_IPS": "192.168.10.2",
        "MONITORING_WORKBUDDY_OPERATORS": (
            '{"owner":{"token":"owner-fixture-token-123456789", "added_by":"Frank"},'
            '"operator":{"token":"operator-fixture-token-123456789","added_by":"Drake"}}'
        ),
    })


OWNER = {"Authorization": "Bearer owner-fixture-token-123456789"}
OPERATOR = {"Authorization": "Bearer operator-fixture-token-123456789"}
PREFIX = "/api/workbuddy/v1"


class WorkBuddyAccessTests(unittest.TestCase):
    def test_device_credentials_and_batch_ownership(self):
        state = MonitoringContainer.demo()
        app = create_monitoring_app(state, monitoring_config=pilot_config())
        with TestClient(app, client=("192.168.10.2", 1234)) as client:
            batch = ScanBatch("mine", 1, datetime.now(timezone.utc), requested_by="workbuddy:owner",
                              status="finished")
            client.portal.call(state.scan_batches.repository.create, batch)
            self.assertEqual(client.get(PREFIX + "/products").status_code, 401)
            self.assertEqual(client.get(PREFIX + "/products", headers=OWNER).status_code, 200)
            self.assertEqual(client.get(PREFIX + "/batches/mine", headers=OWNER).status_code, 200)
            self.assertEqual(client.get(PREFIX + "/batches/mine", headers=OPERATOR).status_code, 404)
            self.assertEqual(client.get(PREFIX + "/batches", headers=OPERATOR).json()["data"], [])
            self.assertEqual(client.get(PREFIX + "/batches", headers=OWNER).json()["data"][0]["task_id"], "mine")
            self.assertEqual(client.get("/api/products", headers=OWNER).status_code, 403)
        with TestClient(app, client=("192.168.10.3", 1234)) as client:
            self.assertEqual(client.get(PREFIX + "/products", headers={**OWNER, "X-Forwarded-For": "192.168.10.2"}).status_code, 403)

    def test_disabled_pilot_has_no_route(self):
        with TestClient(create_monitoring_app()) as client:
            self.assertEqual(client.get(PREFIX + "/products", headers=OWNER).status_code, 404)

    def test_real_pilot_rejects_business_database_even_with_separate_output(self):
        for endpoint in ("3306/cart_monitor", "3307/cart_monitor?port=3306"):
            with self.subTest(endpoint=endpoint), self.assertRaisesRegex(ValueError, "isolated database"):
                load_monitoring_config({
                    "MONITORING_MODE": "real", "MONITORING_WORKBUDDY_ENABLED": "true", "MONITORING_PORT": "8010",
                    "MONITORING_WORKBUDDY_ROOT": "output/workbuddy-test",
                    "MONITORING_ARTIFACT_ROOT": "output/workbuddy-test/artifacts",
                    "MONITORING_LOG_DIR": "output/workbuddy-test/logs",
                    "MONITORING_DATABASE_URL": "mysql+asyncmy://127.0.0.1:" + endpoint,
                })

    def test_explicit_shared_mode_accepts_the_existing_local_service(self):
        config = load_monitoring_config({
            "MONITORING_MODE": "real", "MONITORING_WORKBUDDY_ENABLED": "true",
            "MONITORING_WORKBUDDY_SHARED_DATABASE": "true",
            "MONITORING_DATABASE_URL": "mysql+asyncmy://127.0.0.1:3306/cart_monitor",
        })
        self.assertEqual(config.port, 8000)
        self.assertTrue(config.workbuddy_shared_database)
