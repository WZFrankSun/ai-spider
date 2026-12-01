import unittest

from fastapi.testclient import TestClient

from app.monitoring.api.routes import MonitoringContainer, create_monitoring_app


class PlatformCapabilitiesTests(unittest.TestCase):
    def test_amazon_entry_preserves_market_domains(self):
        state = MonitoringContainer.demo()
        state.mode = "real"
        common = dict(platform="amazon", sku="SKU", name="商品", store_code="H1-A1", added_by="Drake")
        with TestClient(create_monitoring_app(state)) as client:
            for country, hostname in (("DE", "amazon.fr"), ("FR", "amazon.de")):
                response = client.post("/api/products", json={
                    **common, "country": country, "url": f"https://www.{hostname}/dp/B0FJ8QL44H",
                })
                self.assertEqual(response.status_code, 422)
            valid = client.post("/api/products", json={
                **common, "country": "DE", "url": "https://www.amazon.de/Product/dp/B0FJ8QL44H",
            })
            self.assertEqual(valid.status_code, 201)
            self.assertEqual(valid.json()["data"]["target_postal_code"], "10115")
            for platform in ("temu", "unknown"):
                unsupported = client.post("/api/products", json={
                    **common, "platform": platform, "country": "DE", "url": "https://www.temu.com/product",
                })
                self.assertEqual(unsupported.status_code, 422)
                self.assertEqual(unsupported.json()["error"]["code"], "PRODUCT_UNSUPPORTED_PLATFORM")
            self.assertNotIn('<option value="temu">', client.get("/").text)
