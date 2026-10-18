from __future__ import annotations

import unittest
from datetime import date, datetime, timezone

from sqlalchemy import inspect
from sqlalchemy.exc import IntegrityError

from app.models import ActiveExpiry, OptionsHistory
from tests.helpers import create_test_db


class TestModels(unittest.TestCase):
    def setUp(self):
        self.session_factory, self.engine = create_test_db()
        self.session = self.session_factory()

    def tearDown(self):
        self.session.close()

    def test_composite_indexes_registered(self):
        """Verify that all composite indexes are present on the OptionsHistory table."""
        inspector = inspect(self.engine)
        index_names = {idx["name"] for idx in inspector.get_indexes("options_history")}

        expected = {
            "ix_options_history_expiry_timestamp",
            "ix_options_history_expiry_strike",
            "ix_options_history_expiry_ts_strike",
        }
        for name in expected:
            self.assertIn(name, index_names, f"Expected index {name} was not found on table")

    def test_active_expiry_creation(self):
        """Test inserting and querying an ActiveExpiry record."""
        exp = ActiveExpiry(expiry_date=date(2026, 5, 28))
        self.session.add(exp)
        self.session.commit()

        queried = self.session.get(ActiveExpiry, date(2026, 5, 28))
        self.assertIsNotNone(queried)
        self.assertEqual(queried.expiry_date, date(2026, 5, 28))

    def test_cascade_delete(self):
        """Test that deleting an ActiveExpiry automatically cascades and deletes related OptionsHistory rows."""
        exp_date = date(2026, 5, 28)
        exp = ActiveExpiry(expiry_date=exp_date)
        self.session.add(exp)
        self.session.commit()

        ts = datetime.now(timezone.utc)
        opt = OptionsHistory(
            expiry_date=exp_date,
            timestamp=ts,
            strike_price=22500,
            option_type="CE",
            oi=5000,
            volume=1000,
            underlying_value=22500.0,
        )
        self.session.add(opt)
        self.session.commit()

        # Confirm OptionsHistory exists
        count = self.session.query(OptionsHistory).filter_by(expiry_date=exp_date).count()
        self.assertEqual(count, 1)

        # Delete parent ActiveExpiry
        self.session.delete(exp)
        self.session.commit()

        # OptionsHistory must be deleted via cascade
        count_after = self.session.query(OptionsHistory).filter_by(expiry_date=exp_date).count()
        self.assertEqual(count_after, 0)

    def test_option_type_constraint(self):
        """Test that option_type only accepts 'CE' or 'PE'."""
        exp_date = date(2026, 5, 28)
        self.session.add(ActiveExpiry(expiry_date=exp_date))
        self.session.commit()

        # Attempt invalid option_type
        invalid_opt = OptionsHistory(
            expiry_date=exp_date,
            timestamp=datetime.now(timezone.utc),
            strike_price=22500,
            option_type="INVALID",
        )
        self.session.add(invalid_opt)
        with self.assertRaises(IntegrityError):
            self.session.commit()
        self.session.rollback()


if __name__ == "__main__":
    unittest.main()
