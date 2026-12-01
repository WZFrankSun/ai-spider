import unittest

from fastapi.testclient import TestClient

from app.monitoring.api.routes import create_demo_app


class ScanBatchApiTests(unittest.TestCase):
    def test_batch_contract(self):
        with TestClient(create_demo_app()) as client:
            missing = client.get("/api/scan-runs/unknown")
            self.assertEqual(missing.status_code, 404)
            self.assertEqual(missing.json()["error"]["code"], "SCAN_BATCH_NOT_FOUND")
            invalid = client.post("/api/scan-runs", json={"product_ids": ["unknown"]})
            self.assertEqual(invalid.status_code, 400)
            created = client.post("/api/scan-runs", json={"product_ids": ["DE-001"]})
            self.assertEqual(created.status_code, 202)
            task = created.json()["data"]
            self.assertEqual(task["status"], "running")
            self.assertEqual(task["total"], 1)
            self.assertEqual(client.get("/api/scan-runs/queue").status_code, 200)
            response = client.get(f"/api/scan-runs/{task['task_id']}?include_items=false")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["data"]["items"], [])
