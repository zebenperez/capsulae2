from datetime import datetime, timezone
from decimal import Decimal

from django.test import SimpleTestCase

from store.management.commands.import_store_costs import latest_costs, plan_costs


class StoreCostImportTests(SimpleTestCase):
    def setUp(self):
        self.cutoff = datetime(2026, 12, 2, tzinfo=timezone.utc)
        self.cost = {
            "id": "1",
            "product_id": "1289",
            "from_date": "2023-11-21 12:23:06.011669+00",
            "to_date": "2023-11-21 12:23:06.011686+00",
            "min_units": "0",
            "pvp": "10.07",
        }

    def test_expired_last_known_cost_keeps_its_original_date(self):
        rows = {
            "1": self.cost,
            "2": {**self.cost, "id": "2", "from_date": "2027-01-01 00:00:00+00", "pvp": "15.00"},
            "3": {**self.cost, "id": "3", "from_date": "2024-01-01 00:00:00+00", "min_units": "10"},
        }
        costs, unresolved = latest_costs(rows, {"1289"}, self.cutoff)

        self.assertEqual(costs, {"1289": (Decimal("10.07"), datetime(2023, 11, 21, 12, 23, 6, 11669, timezone.utc))})
        self.assertFalse(unresolved)

    def test_different_amounts_on_the_latest_date_require_review(self):
        rows = {"1": self.cost, "2": {**self.cost, "id": "2", "pvp": "11.00"}}

        self.assertEqual(latest_costs(rows, {"1289"}, self.cutoff), ({}, {"1289"}))

    def test_existing_cost_is_preserved(self):
        source = {"1289": {"company_id": "1", "code": "9788427239692", "name": "Producto"}}
        destination = [{"id": 181, "company_id": 2, "code": "9788427239692", "name": "Producto"}]
        costs, _ = latest_costs({"1": self.cost}, source.keys(), self.cutoff)

        plan, skipped = plan_costs(source, costs, {"1": 2}, destination, {181})

        self.assertFalse(plan)
        self.assertEqual(skipped["coste existente conservado"], 1)
