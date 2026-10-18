from __future__ import annotations

import unittest
from datetime import date, datetime, timedelta, timezone

from app.background import (
    ENFORCE_MARKET_HOURS,
    USER_AGENTS,
    _build_nse_client,
    _days_to_expiry,
    _extract_data_rows,
    _extract_top_expiry_dates,
    _parse_expiry_date,
    append_options_history,
    cleanup_old_options_history,
    get_market_hours_enforcement,
    set_market_hours_enforcement,
    should_run_ingest,
    sync_active_expiries,
    toggle_market_hours_enforcement,
)
from app.models import ActiveExpiry, OptionsHistory
from tests.helpers import create_test_db


class TestBackground(unittest.TestCase):
    def setUp(self):
        self.session_factory, self.engine = create_test_db()
        self.session = self.session_factory()

    def tearDown(self):
        self.session.close()
        # Ensure market hours enforcement is reset to True
        set_market_hours_enforcement(True)

    def test_parse_expiry_date(self):
        """Test parsing valid and invalid date formats."""
        self.assertEqual(_parse_expiry_date("28-May-2026"), date(2026, 5, 28))
        self.assertEqual(_parse_expiry_date("28-05-2026"), date(2026, 5, 28))
        with self.assertRaises(ValueError):
            _parse_expiry_date("invalid-date-string")

    def test_days_to_expiry(self):
        """Test DTE computation is at least 1."""
        now = datetime(2026, 5, 20, 10, 0, tzinfo=timezone.utc)
        self.assertEqual(_days_to_expiry(date(2026, 5, 25), now), 5)
        # Even on expiration day or past, minimum DTE is 1
        self.assertEqual(_days_to_expiry(date(2026, 5, 20), now), 1)
        self.assertEqual(_days_to_expiry(date(2026, 5, 15), now), 1)

    def test_extract_top_expiry_dates(self):
        """Test extraction of expiry dates from different NSE payload shapes."""
        payload_v1 = {"expiryDates": ["28-May-2026", "04-Jun-2026", "11-Jun-2026"]}
        extracted = _extract_top_expiry_dates(payload_v1, limit=2)
        self.assertEqual(extracted, [date(2026, 5, 28), date(2026, 6, 4)])

        payload_v2 = {"records": {"expiryDates": ["25-Jun-2026", "30-Jul-2026"]}}
        extracted_v2 = _extract_top_expiry_dates(payload_v2, limit=5)
        self.assertEqual(extracted_v2, [date(2026, 6, 25), date(2026, 7, 30)])

    def test_extract_data_rows(self):
        """Test extracting row data from records or filtered payload shapes."""
        payload = {"records": {"data": [{"strikePrice": 22500}]}}
        self.assertEqual(len(_extract_data_rows(payload)), 1)

        payload_filtered = {"filtered": {"data": [{"strikePrice": 22600}]}}
        self.assertEqual(len(_extract_data_rows(payload_filtered)), 1)

    def test_sync_active_expiries(self):
        """Test cold-start insertion and set-difference syncing."""
        d1 = date(2026, 5, 7)
        d2 = date(2026, 5, 14)
        d3 = date(2026, 5, 21)

        # Cold start
        synced = sync_active_expiries(self.session, [d1, d2])
        self.assertEqual(synced, [d1, d2])
        count = self.session.query(ActiveExpiry).count()
        self.assertEqual(count, 2)

        # Ongoing sync: d1 expired, d3 added
        synced2 = sync_active_expiries(self.session, [d2, d3])
        self.assertEqual(synced2, [d2, d3])
        remaining = [e.expiry_date for e in self.session.query(ActiveExpiry).order_by(ActiveExpiry.expiry_date).all()]
        self.assertEqual(remaining, [d2, d3])

    def test_ttl_cleanup(self):
        """Test deleting rows older than TTL cutoff."""
        now = datetime.now(timezone.utc)
        old_time = now - timedelta(days=10)
        recent_time = now - timedelta(days=2)

        exp_date = date(2026, 5, 28)
        self.session.add(ActiveExpiry(expiry_date=exp_date))
        self.session.commit()

        # Add an old row
        self.session.add(
            OptionsHistory(
                expiry_date=exp_date,
                timestamp=old_time,
                strike_price=22500,
                option_type="CE",
            )
        )
        # Add a recent row
        self.session.add(
            OptionsHistory(
                expiry_date=exp_date,
                timestamp=recent_time,
                strike_price=22500,
                option_type="CE",
            )
        )
        self.session.commit()

        deleted = cleanup_old_options_history(self.session, ttl_days=7)
        self.assertEqual(deleted, 1)

        remaining = self.session.query(OptionsHistory).all()
        self.assertEqual(len(remaining), 1)
        self.assertAlmostEqual(
            abs((remaining[0].timestamp.replace(tzinfo=timezone.utc) - recent_time).total_seconds()),
            0.0,
            delta=1.0,
        )

    def test_market_hours_gate_management(self):
        """Test toggling and setting market-hours enforcement."""
        self.assertTrue(get_market_hours_enforcement())

        # Toggle to False
        toggled = toggle_market_hours_enforcement()
        self.assertFalse(toggled)
        self.assertFalse(get_market_hours_enforcement())
        self.assertTrue(should_run_ingest())  # Always runs when bypassed

        # Set explicitly
        set_market_hours_enforcement(True)
        self.assertTrue(get_market_hours_enforcement())

    def test_client_builder_and_user_agents(self):
        """Test NSE client generation with headers and user agents."""
        client = _build_nse_client()
        self.assertIn(client.headers["User-Agent"], USER_AGENTS)
        self.assertIn("Sec-Ch-Ua", client.headers)
        self.assertEqual(client.headers["Referer"], "https://www.nseindia.com/option-chain")
        client.close()

    def test_append_options_history_batch(self):
        """Test batch parsing and vectorized Greeks calculation during append_options_history."""
        exp_date = date(2026, 5, 28)
        self.session.add(ActiveExpiry(expiry_date=exp_date))
        self.session.commit()

        payload = {
            "records": {
                "underlyingValue": 22500.0,
                "data": [
                    {
                        "strikePrice": 22500,
                        "expiryDate": "28-May-2026",
                        "CE": {
                            "strikePrice": 22500,
                            "expiryDate": "28-May-2026",
                            "openInterest": 50000,
                            "pchangeinOpenInterest": 10.5,
                            "totalTradedVolume": 250000,
                            "impliedVolatility": 14.5,
                            "lastPrice": 120.0,
                            "change": 15.0,
                            "bidQty": 50,
                            "bidprice": 119.5,
                            "askPrice": 120.5,
                            "askQty": 50,
                        },
                        "PE": {
                            "strikePrice": 22500,
                            "expiryDate": "28-May-2026",
                            "openInterest": 60000,
                            "pchangeinOpenInterest": -4.2,
                            "totalTradedVolume": 300000,
                            "impliedVolatility": 15.0,
                            "lastPrice": 110.0,
                            "change": -12.0,
                            "bidQty": 60,
                            "bidprice": 109.5,
                            "askPrice": 110.5,
                            "askQty": 60,
                        },
                    }
                ],
            }
        }

        inserted = append_options_history(self.session, payload, {exp_date})
        self.assertEqual(inserted, 2)

        rows = self.session.query(OptionsHistory).filter_by(expiry_date=exp_date).all()
        self.assertEqual(len(rows), 2)
        ce_row = next(r for r in rows if r.option_type == "CE")
        pe_row = next(r for r in rows if r.option_type == "PE")

        self.assertAlmostEqual(ce_row.underlying_value, 22500.0)
        self.assertTrue(0.0 < ce_row.delta < 1.0)
        self.assertTrue(-1.0 < pe_row.delta < 0.0)
        self.assertTrue(ce_row.gamma > 0.0)
        self.assertTrue(ce_row.theta < 0.0)


if __name__ == "__main__":
    unittest.main()
