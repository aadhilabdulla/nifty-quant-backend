from __future__ import annotations

import unittest
from datetime import date

import numpy as np

from app.background import _calculate_greeks, compute_greeks_vectorized


class TestGreeks(unittest.TestCase):
    def test_vectorized_greeks_accuracy(self):
        """Test accuracy of vectorized Greeks against theoretical Black-Scholes properties."""
        strikes = np.array([22000.0, 22500.0, 23000.0])
        ivs = np.array([15.0, 15.0, 15.0])
        dtes = np.array([5.0, 5.0, 5.0])

        # Test Calls
        is_call = np.array([True, True, True])
        c_deltas, c_gammas, c_thetas = compute_greeks_vectorized(
            underlying_value=22500.0,
            strikes=strikes,
            ivs=ivs,
            dtes=dtes,
            is_call=is_call,
            risk_free_rate_pct=7.0,
        )

        # Call Delta must be strictly between 0 and 1
        for d in c_deltas:
            self.assertTrue(0.0 < d < 1.0, f"Call Delta out of bounds: {d}")

        # In-the-money Call (22000) delta > at-the-money (22500) > out-of-the-money (23000)
        self.assertGreater(c_deltas[0], c_deltas[1])
        self.assertGreater(c_deltas[1], c_deltas[2])

        # Test Puts
        is_put = np.array([False, False, False])
        p_deltas, p_gammas, p_thetas = compute_greeks_vectorized(
            underlying_value=22500.0,
            strikes=strikes,
            ivs=ivs,
            dtes=dtes,
            is_call=is_put,
            risk_free_rate_pct=7.0,
        )

        # Put Delta must be strictly between -1 and 0
        for d in p_deltas:
            self.assertTrue(-1.0 < d < 0.0, f"Put Delta out of bounds: {d}")

        # Put-Call Parity for Delta: Delta_call - Delta_put == 1.0
        for cd, pd in zip(c_deltas, p_deltas):
            self.assertAlmostEqual(cd - pd, 1.0, places=7)

        # Gamma must be positive and identical for Call and Put
        for cg, pg in zip(c_gammas, p_gammas):
            self.assertGreater(cg, 0.0)
            self.assertAlmostEqual(cg, pg, places=9)

        # Theta should be negative (time decay for long option holders)
        for ct, pt in zip(c_thetas, p_thetas):
            self.assertLess(ct, 0.0)
            self.assertLess(pt, 0.0)

    def test_edge_cases_and_invalid_inputs(self):
        """Test handling of NaN, zero, and invalid values without runtime errors."""
        strikes = np.array([22500.0, 0.0, 22500.0, 22500.0])
        ivs = np.array([15.0, 15.0, 0.0, -5.0])
        dtes = np.array([5.0, 5.0, 5.0, 5.0])
        is_call = np.array([True, True, True, True])

        deltas, gammas, thetas = compute_greeks_vectorized(
            underlying_value=22500.0,
            strikes=strikes,
            ivs=ivs,
            dtes=dtes,
            is_call=is_call,
        )

        # First entry is valid
        self.assertFalse(np.isnan(deltas[0]))
        self.assertFalse(np.isnan(gammas[0]))
        self.assertFalse(np.isnan(thetas[0]))

        # Invalid entries (strike=0, iv=0, iv<0) must return NaN
        self.assertTrue(np.isnan(deltas[1]))
        self.assertTrue(np.isnan(deltas[2]))
        self.assertTrue(np.isnan(deltas[3]))

    def test_underlying_none_or_zero(self):
        """Test that underlying <= 0 or None returns all NaNs safely."""
        strikes = np.array([22500.0])
        ivs = np.array([15.0])
        dtes = np.array([5.0])
        is_call = np.array([True])

        d1, g1, t1 = compute_greeks_vectorized(None, strikes, ivs, dtes, is_call)
        self.assertTrue(np.isnan(d1[0]))

        d2, g2, t2 = compute_greeks_vectorized(0.0, strikes, ivs, dtes, is_call)
        self.assertTrue(np.isnan(d2[0]))

    def test_single_contract_wrapper(self):
        """Test _calculate_greeks single-point wrapper."""
        d, g, t = _calculate_greeks(
            underlying_value=22500.0,
            strike_price=22500,
            iv_pct=15.0,
            expiry_date=date(2026, 4, 30),
            option_type="CE",
        )
        self.assertIsNotNone(d)
        self.assertIsNotNone(g)
        self.assertIsNotNone(t)
        self.assertTrue(0.0 < d < 1.0)
        self.assertTrue(g > 0.0)
        self.assertTrue(t < 0.0)

        # Invalid call returns None
        d_inv, g_inv, t_inv = _calculate_greeks(
            underlying_value=None,
            strike_price=22500,
            iv_pct=15.0,
            expiry_date=date(2026, 4, 30),
            option_type="CE",
        )
        self.assertIsNone(d_inv)
        self.assertIsNone(g_inv)
        self.assertIsNone(t_inv)


if __name__ == "__main__":
    unittest.main()
