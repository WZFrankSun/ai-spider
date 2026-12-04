import json
import unittest
from dataclasses import replace

from fastapi.testclient import TestClient

from app.monitoring.api.routes import MonitoringContainer, create_monitoring_app
from app.monitoring.application.workbuddy_previews import PreviewNotFound, PreviewStore

from test_workbuddy_access import OPERATOR, OWNER, PREFIX, pilot_config


class PreviewExpirationTests(unittest.IsolatedAsyncioTestCase):
    async def test_expired_preview_never_calls_write(self):
        now = 0
        store = PreviewStore(now=lambda: now)
        preview = await store.create("owner", "scan", {"product_ids": ["one"]})

        async def execute(_row):
            self.fail("Expired preview wrote data")

        now = 600
        with self.assertRaises(PreviewNotFound):
            await store.confirm(preview.id, "owner", execute)


class WorkBuddyPreviewTests(unittest.TestCase):
    def test_katie_and_rocky_can_confirm_product_entry(self):
        state = MonitoringContainer.demo()
        state.mode = "real"
        config = pilot_config()
        operators = json.loads(config.workbuddy_operators)
        operators["owner"]["added_by"] = "Katie"
        operators["operator"]["added_by"] = "Rocky"
        config = replace(config, workbuddy_operators=json.dumps(operators))
        with TestClient(create_monitoring_app(state, monitoring_config=config),
                        client=("127.0.0.1", 1234)) as client:
            for name, headers in (("Katie", OWNER), ("Rocky", OPERATOR)):
                with self.subTest(name=name):
                    response = client.post(PREFIX + "/products/preview", headers=headers, json={
                        "platform": "amazon", "country": "DE", "store_code": "H1-A1", "name": "Fixture",
                        "sku": "WB-" + name, "url": "https://www.amazon.de/dp/B0FJ8QL44H",
                    })
                    self.assertEqual(response.status_code, 200, response.text)
                    preview = response.json()["data"]
                    self.assertEqual(preview["details"]["added_by"], name)
                    result = client.post(PREFIX + "/confirm", headers=headers, json={"preview_id": preview["preview_id"]})
                    self.assertEqual(result.status_code, 200, result.text)
                    product = client.portal.call(state.products.get, result.json()["data"]["product_id"])
                    self.assertEqual(product.added_by, name)

    def test_preview_is_bound_to_owner_and_confirm_replays_saved_result(self):
        state = MonitoringContainer.demo()
        state.mode = "real"
        with TestClient(create_monitoring_app(state, monitoring_config=pilot_config()),
                        client=("127.0.0.1", 1234)) as client:
            data = dict(platform="amazon", country="DE", store_code="H1-A1", name="Fixture", sku="WB-FIXTURE",
                        url="https://www.amazon.de/dp/B0FJ8QL44H")
            before = len(client.portal.call(state.products.list_all))
            response = client.post(PREFIX + "/products/preview", headers=OWNER, json=data)
            self.assertEqual(response.status_code, 200, response.text)
            preview = response.json()["data"]
            token = {"preview_id": preview["preview_id"]}
            self.assertEqual(preview["details"]["added_by"], "Frank")
            self.assertEqual(client.post(PREFIX + "/confirm", headers=OPERATOR, json=token).status_code, 404)
            self.assertEqual(client.post(PREFIX + "/confirm", headers=OWNER,
                                         json={**token, "sku": "OTHER"}).status_code, 422)
            first = client.post(PREFIX + "/confirm", headers=OWNER, json=token)
            self.assertEqual(first.status_code, 200, first.text)
            second = client.post(PREFIX + "/confirm", headers=OWNER, json=token)
            self.assertEqual(second.json(), first.json())
            self.assertEqual(len(client.portal.call(state.products.list_all)), before + 1)

    def test_full_scan_scope_changed_is_rejected(self):
        state = MonitoringContainer.demo()
        with TestClient(create_monitoring_app(state, monitoring_config=pilot_config()),
                        client=("127.0.0.1", 1234)) as client:
            preview = client.post(PREFIX + "/batches/preview", headers=OWNER, json={"country": "DE"}).json()["data"]
            client.portal.call(state.products.delete_many, ["DE-001"])
            result = client.post(PREFIX + "/confirm", headers=OWNER, json={"preview_id": preview["preview_id"]})
            self.assertEqual(result.status_code, 409)
            self.assertEqual(state.scan_batches.repository.batches, {})
