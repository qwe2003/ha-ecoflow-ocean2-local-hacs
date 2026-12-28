"""Verify the standalone kWh ledger with synthetic power samples."""

import importlib.util
import math
import unittest
from pathlib import Path


_ENERGY_PATH = (
    Path(__file__).resolve().parents[1]
    / "custom_components"
    / "ecoflow_ocean2"
    / "energy.py"
)
_SPEC = importlib.util.spec_from_file_location("ecoflow_ocean2_energy", _ENERGY_PATH)
energy = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(energy)


def sample(house=0, grid=0, solar=0, battery=0):
    return {
        "house": house,
        "grid": grid,
        "solar": solar,
        "battery_power": battery,
        "soc": 50,
    }


class StoredEnergyEstimateTest(unittest.TestCase):
    def test_requires_a_positive_finite_capacity(self):
        for capacity in (None, True, 0, -10, math.nan, math.inf, "10"):
            with self.subTest(capacity=capacity):
                self.assertFalse(energy.valid_battery_capacity(capacity))
        self.assertTrue(energy.valid_battery_capacity(10.048))

    def test_estimates_energy_at_empty_partial_and_full_system_soc(self):
        for soc, expected in ((0, 0), (25, 2.512), (100, 10.048)):
            with self.subTest(soc=soc):
                self.assertAlmostEqual(
                    energy.estimate_battery_energy(10.048, soc), expected
                )


class EnergyLedgerTest(unittest.TestCase):
    def test_integrates_each_direction_in_kilowatt_hours(self):
        ledger = energy.EnergyLedger({})
        ledger.update(sample(600, 600, 1200, 300), 0)
        ledger.update(sample(1200, -1200, 600, -600), 60)
        totals = ledger.update(sample(1800, -1200, 0, -600), 120)
        expected = {
            "pv_produced_energy": 0.02,
            "grid_imported_energy": 0.005,
            "grid_exported_energy": 0.03,
            "battery_charged_energy": 0.0025,
            "battery_discharged_energy": 0.015,
            "house_consumed_energy": 0.04,
        }
        self.assertEqual(totals.keys(), expected.keys())
        for key, value in expected.items():
            with self.subTest(key=key):
                self.assertAlmostEqual(totals[key], value)

    def test_applies_grid_deadband_to_both_directions(self):
        ledger = energy.EnergyLedger({})
        ledger.update(sample(grid=29.99), 0)
        totals = ledger.update(sample(grid=-29.99), 60)
        self.assertEqual(totals["grid_imported_energy"], 0)
        self.assertEqual(totals["grid_exported_energy"], 0)

        ledger.update(sample(grid=30), 120)
        totals = ledger.update(sample(grid=-30), 180)
        self.assertAlmostEqual(totals["grid_imported_energy"], 0.0005)
        self.assertAlmostEqual(totals["grid_exported_energy"], 0.00025)

    def test_restores_totals_and_skips_stale_and_explicit_gaps(self):
        key = "house_consumed_energy"
        ledger = energy.EnergyLedger({key: 10.0})
        load = sample(house=600)
        self.assertEqual(ledger.update(load, 1_000)[key], 10.0)
        self.assertAlmostEqual(ledger.update(load, 1_120)[key], 10.02)
        self.assertAlmostEqual(ledger.update(load, 1_241)[key], 10.02)
        self.assertAlmostEqual(ledger.update(load, 1_301)[key], 10.03)
        ledger.gap()
        self.assertAlmostEqual(ledger.update(load, 1_361)[key], 10.03)
        self.assertAlmostEqual(ledger.update(load, 1_421)[key], 10.04)

    def test_rejects_nonfinite_power_and_resumes_after_gap(self):
        key = "house_consumed_energy"
        ledger = energy.EnergyLedger({})
        load = sample(house=600)
        ledger.update(load, 0)
        self.assertEqual(ledger.update(sample(house=math.nan), 30)[key], 0)
        self.assertEqual(ledger.update(load, 60)[key], 0)
        self.assertAlmostEqual(ledger.update(load, 120)[key], 0.01)

    def test_duplicate_and_out_of_order_samples_do_not_change_baseline(self):
        key = "house_consumed_energy"
        ledger = energy.EnergyLedger({})
        load = sample(house=600)
        ledger.update(load, 60)
        self.assertEqual(ledger.update(sample(house=1200), 60)[key], 0)
        self.assertEqual(ledger.update(sample(house=1200), 50)[key], 0)
        totals = ledger.update(load, 120)
        self.assertAlmostEqual(totals[key], 0.01)
        totals[key] = 9
        self.assertAlmostEqual(ledger.update(load, 180)[key], 0.02)

    def test_negative_solar_and_house_never_reduce_totals(self):
        ledger = energy.EnergyLedger(
            {"pv_produced_energy": 2.0, "house_consumed_energy": 3.0}
        )
        load = sample(house=-250, solar=-500)
        ledger.update(load, 0)
        totals = ledger.update(load, 60)
        self.assertEqual(totals["pv_produced_energy"], 2.0)
        self.assertEqual(totals["house_consumed_energy"], 3.0)
