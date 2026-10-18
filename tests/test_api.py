from __future__ import annotations

import unittest
from datetime import date

from fastapi.testclient import TestClient

from app.background import set_market_hours_enforcement
from app.database import get_db
from app.main import app
from tests.helpers import create_test_db, seed_test_data


class TestAPI(unittest.TestCase):
    def setUp(self):
        self.session_factory, self.engine = create_test_db()
        self.session = self.session_factory()
        self.expiry_date = seed_test_data(self.session)
        self.expiry_str = self.expiry_date.isoformat()

        def override_get_db():
            db = self.session_factory()
            try:
                yield db
            finally:
                db.close()

        app.dependency_overrides[get_db] = override_get_db
        self.client = TestClient(app)

    def tearDown(self):
        app.dependency_overrides.clear()
        self.session.close()
        set_market_hours_enforcement(True)

    def test_get_expiries(self):
        """Test /api/expiries and /api/expires."""
        resp = self.client.get("/api/expiries")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(len(data), 1)
        self.assertEqual(data[0]["expiry_date"], self.expiry_str)

        # Alias route
        alias_resp = self.client.get("/api/expires")
        self.assertEqual(alias_resp.status_code, 200)
        self.assertEqual(alias_resp.json(), data)

    def test_get_chain(self):
        """Test /api/chain/{expiry_date}."""
        resp = self.client.get(f"/api/chain/{self.expiry_str}")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(len(data), 6)  # 3 strikes * 2 option types
        self.assertEqual(data[0]["expiry_date"], self.expiry_str)

        # Latest alias
        latest_resp = self.client.get(f"/api/chain/{self.expiry_str}/latest")
        self.assertEqual(latest_resp.status_code, 200)
        self.assertEqual(len(latest_resp.json()), 6)

    def test_get_strikes(self):
        """Test /api/strikes/{expiry_date}."""
        resp = self.client.get(f"/api/strikes/{self.expiry_str}")
        self.assertEqual(resp.status_code, 200)
        strikes = resp.json()
        self.assertEqual(strikes, [22400, 22500, 22600])

    def test_get_pcr(self):
        """Test /api/pcr/{expiry_date}."""
        resp = self.client.get(f"/api/pcr/{self.expiry_str}")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["expiry_date"], self.expiry_str)
        self.assertEqual(len(data["data"]), 2)

    def test_get_summary(self):
        """Test /api/summary."""
        resp = self.client.get("/api/summary")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["spot_price"], 22500.0)
        self.assertIn("last_update_timestamp", data)

    def test_get_summary_empty_db_returns_404(self):
        """Test /api/summary returns 404 Not Found when no records exist."""
        # Create a fresh empty DB
        empty_session_factory, _ = create_test_db()

        def override_empty_db():
            db = empty_session_factory()
            try:
                yield db
            finally:
                db.close()

        app.dependency_overrides[get_db] = override_empty_db
        resp = self.client.get("/api/summary")
        self.assertEqual(resp.status_code, 404)
        self.assertIn("No market data available", resp.json()["detail"])

    def test_get_analytics_graph(self):
        """Test /api/analytics/graph with and without strike range."""
        resp = self.client.get(
            "/api/analytics/graph",
            params={"expiry_date": self.expiry_str, "metric": "oi", "strike_range": "22400-22500"},
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["metric"], "oi")
        self.assertEqual(data["strike_range"], "22400-22500")
        self.assertEqual(len(data["data"]), 2)

        # Invalid strike range returns 422
        bad_resp = self.client.get(
            "/api/analytics/graph",
            params={"expiry_date": self.expiry_str, "strike_range": "22500-22000"},
        )
        self.assertEqual(bad_resp.status_code, 422)

    def test_get_analytics_range_summary(self):
        """Test /api/analytics/range-summary."""
        resp = self.client.get(
            "/api/analytics/range-summary",
            params={"expiry_date": self.expiry_str, "strike_range": ">=22400"},
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["expiry_date"], self.expiry_str)
        self.assertEqual(data["strike_range"], ">=22400")
        self.assertEqual(len(data["data"]), 2)
        self.assertIn("ce", data["data"][0])
        self.assertIn("pe", data["data"][0])

    def test_market_hours_gate_api(self):
        """Test /api/market-hours-gate and /api/market-hours-status."""
        # Initial status
        status_resp = self.client.get("/api/market-hours-status")
        self.assertEqual(status_resp.status_code, 200)
        self.assertTrue(status_resp.json()["enforce_market_hours"])

        # Turn OFF market hours restriction
        off_resp = self.client.get("/api/market-hours-gate?enabled=false")
        self.assertEqual(off_resp.status_code, 200)
        self.assertFalse(off_resp.json()["enforce_market_hours"])
        self.assertEqual(off_resp.json()["status"], "BYPASSED")

        # Toggle (should turn back ON)
        toggle_resp = self.client.get("/api/market-hours-gate")
        self.assertEqual(toggle_resp.status_code, 200)
        self.assertTrue(toggle_resp.json()["enforce_market_hours"])
        self.assertEqual(toggle_resp.json()["status"], "ENFORCED")

        # Set explicitly ON
        on_resp = self.client.get("/api/market-hours-gate?enabled=true")
        self.assertEqual(on_resp.status_code, 200)
        self.assertTrue(on_resp.json()["enforce_market_hours"])

    def test_swagger_docs_protected_by_basic_auth(self):
        """Test /docs, /redoc, and /openapi.json require HTTP Basic Authentication."""
        # Unauthenticated requests must receive 401 Unauthorized with WWW-Authenticate header
        for path in ("/docs", "/redoc", "/openapi.json"):
            resp = self.client.get(path)
            self.assertEqual(resp.status_code, 401, f"{path} should be protected by 401")
            self.assertIn("Basic", resp.headers.get("www-authenticate", ""))

        # Invalid credentials must fail
        bad_auth = self.client.get("/docs", auth=("wrong_user", "wrong_pass"))
        self.assertEqual(bad_auth.status_code, 401)

        # Valid credentials must succeed
        valid_docs = self.client.get("/docs", auth=("Username", "Password"))
        self.assertEqual(valid_docs.status_code, 200)

        valid_openapi = self.client.get("/openapi.json", auth=("Username", "Password"))
        self.assertEqual(valid_openapi.status_code, 200)
        self.assertIn("openapi", valid_openapi.json())

        valid_redoc = self.client.get("/redoc", auth=("Username", "Password"))
        self.assertEqual(valid_redoc.status_code, 200)


if __name__ == "__main__":
    unittest.main()
