from __future__ import annotations

import unittest
from datetime import date

from app.api.router import _parse_strike_range
from app.controllers import (
    _resolve_average,
    get_active_expiries,
    get_analytics_graph,
    get_analytics_range_summary,
    get_intraday_pcr_trend,
    get_latest_market_summary,
    get_latest_option_chain_snapshot,
    get_unique_strikes_for_expiry,
)
from tests.helpers import create_test_db, seed_test_data


class TestControllers(unittest.TestCase):
    def setUp(self):
        self.session_factory, self.engine = create_test_db()
        self.session = self.session_factory()
        self.expiry_date = seed_test_data(self.session)

    def tearDown(self):
        self.session.close()

    def test_resolve_average(self):
        """Test weighted average prioritization and fallback to arithmetic mean."""
        # Weighted average when total_weight > 0
        weighted = _resolve_average(weighted_sum=1500.0, total_weight=100, simple_average=12.0)
        self.assertEqual(weighted, 15.0)

        # Fallback to simple average when total_weight is 0
        fallback = _resolve_average(weighted_sum=None, total_weight=0, simple_average=14.5)
        self.assertEqual(fallback, 14.5)

        # Default 0.0 when both are None/zero
        default = _resolve_average(weighted_sum=None, total_weight=0, simple_average=None)
        self.assertEqual(default, 0.0)

    def test_parse_strike_range(self):
        """Test parsing min-max, >=min, <=max, and error cases."""
        self.assertEqual(_parse_strike_range("22000-22500"), (22000, 22500))
        self.assertEqual(_parse_strike_range(">=22000"), (22000, None))
        self.assertEqual(_parse_strike_range("<=22500"), (None, 22500))
        self.assertEqual(_parse_strike_range(None), (None, None))
        self.assertEqual(_parse_strike_range(""), (None, None))

        with self.assertRaises(Exception):
            _parse_strike_range("22500-22000")  # low > high

        with self.assertRaises(Exception):
            _parse_strike_range("invalid_range")

    def test_get_active_expiries(self):
        """Test fetching active expiries."""
        expiries = get_active_expiries(self.session, limit=5)
        self.assertEqual(len(expiries), 1)
        self.assertEqual(expiries[0].expiry_date, self.expiry_date)

    def test_get_latest_option_chain_snapshot(self):
        """Test snapshot fetching retrieves only the latest timestamp."""
        rows = get_latest_option_chain_snapshot(self.session, self.expiry_date)
        # 3 strikes * 2 option types = 6 rows in the latest timestamp
        self.assertEqual(len(rows), 6)
        strikes = {r.strike_price for r in rows}
        self.assertEqual(strikes, {22400, 22500, 22600})

    def test_get_intraday_pcr_trend(self):
        """Test PCR trend calculation across timestamps."""
        pcr_resp = get_intraday_pcr_trend(self.session, self.expiry_date)
        self.assertEqual(pcr_resp.expiry_date, self.expiry_date)
        # 2 timestamps seeded
        self.assertEqual(len(pcr_resp.data), 2)
        for point in pcr_resp.data:
            self.assertGreater(point.pcr_value, 0.0)

    def test_get_analytics_graph(self):
        """Test timestamp-wise metric aggregation for CE and PE legs."""
        graph = get_analytics_graph(
            session=self.session,
            expiry_date=self.expiry_date,
            metric="oi",
            strike_min=22400,
            strike_max=22500,
        )
        self.assertEqual(graph.metric, "oi")
        self.assertEqual(graph.strike_range, "22400-22500")
        self.assertEqual(len(graph.data), 2)
        for pt in graph.data:
            self.assertGreater(pt.ce_value, 0.0)
            self.assertGreater(pt.pe_value, 0.0)

        # Test non-additive metric (iv) produces an average (~14.0) rather than a sum (~28.0)
        iv_graph = get_analytics_graph(
            session=self.session,
            expiry_date=self.expiry_date,
            metric="iv",
            strike_min=22400,
            strike_max=22500,
        )
        self.assertEqual(iv_graph.metric, "iv")
        for pt in iv_graph.data:
            # Seed data has IV = 14.0 for CE and 14.5 for PE
            self.assertAlmostEqual(pt.ce_value, 14.0, places=1)
            self.assertAlmostEqual(pt.pe_value, 14.5, places=1)

    def test_get_analytics_range_summary(self):
        """Test range summary with OI, volume, PCR, and weighted Greeks."""
        summary = get_analytics_range_summary(
            session=self.session,
            expiry_date=self.expiry_date,
            strike_min=22400,
            strike_max=22600,
        )
        self.assertEqual(summary.expiry_date, self.expiry_date)
        self.assertEqual(len(summary.data), 2)
        for pt in summary.data:
            self.assertGreater(pt.total_oi, 0)
            self.assertGreater(pt.total_volume, 0)
            self.assertGreater(pt.pcr_value, 0.0)
            self.assertIsNotNone(pt.ce.iv)
            self.assertIsNotNone(pt.pe.delta)

    def test_get_unique_strikes_for_expiry(self):
        """Test retrieving unique strikes in ascending order."""
        strikes = get_unique_strikes_for_expiry(self.session, self.expiry_date)
        self.assertEqual(strikes, [22400, 22500, 22600])

    def test_get_latest_market_summary(self):
        """Test market summary spot price and timestamp."""
        summary = get_latest_market_summary(self.session)
        self.assertEqual(summary.spot_price, 22500.0)
        self.assertIsNotNone(summary.last_update_timestamp)


if __name__ == "__main__":
    unittest.main()
