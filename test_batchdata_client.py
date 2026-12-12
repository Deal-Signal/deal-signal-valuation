import unittest
from datetime import date, timedelta

import batchdata_client as bd
import pipeline
import valuation as v

CFG = v.load_config()
ADDRESS = {"street": "1037 S Paxon St", "city": "Philadelphia", "state": "PA", "zip": "19143"}
ANSWERS = {
    "roof": "Replace", "hvac": "Good", "kitchen": "Dated", "baths": "Updated",
    "major_issues": "No", "systems_issues": "No", "occupancy": "Vacant",
    "mortgage_balance": 90000, "asking_price": 145000,
}

SUBJECT_PROP = {
    "address": {"county": "Philadelphia", "latitude": 39.9400, "longitude": -75.2100},
    "building": {"livingAreaSquareFeet": 1500, "bedroomCount": 3, "bathroomCount": 1.5,
                 "yearBuilt": 1925, "buildingType": "Single Family"},
    "valuation": {"confidenceScore": 85, "estimatedValue": 240000},
}


def comp_prop(i, price=300000, lat_offset=0.002, flip=120, doc="Warranty Deed"):
    return {
        "address": {"street": f"{i} Test St", "city": "Philadelphia", "state": "PA", "zip": "19143",
                    "latitude": 39.9400 + lat_offset, "longitude": -75.2100},
        "building": {"livingAreaSquareFeet": 1500},
        "sale": {"lastSale": {"price": price, "saleDate": (date.today() - timedelta(days=30)).isoformat(), "documentType": doc,
                              "transactionType": "Resale"},
                 "priorSale": {"price": price - 40000}, "flipLength": flip},
    }


def fake_post(comps_by_radius):
    """Returns the subject on lookup, and a different comps list per search radius."""
    calls = {"search": []}

    def post(path, body):
        if "lookup" in path:
            return {"results": {"properties": [SUBJECT_PROP]}}
        radius = body["options"]["distanceMiles"]
        calls["search"].append(radius)
        return {"results": {"properties": comps_by_radius.get(radius, [])}}

    return post, calls


class Normalizers(unittest.TestCase):
    def test_subject(self):
        s = bd.normalize_subject(SUBJECT_PROP)
        self.assertEqual(s["sqft"], 1500)
        self.assertEqual(s["property_type"], "single_family")
        self.assertEqual(s["confidence_score"], 85)

    def test_comp_distance_and_fields(self):
        s = bd.normalize_subject(SUBJECT_PROP)
        c = bd.normalize_comp(comp_prop(1, lat_offset=0.0145), s)  # about 1 mile north
        self.assertAlmostEqual(c["distance_miles"], 1.0, delta=0.05)
        self.assertEqual(c["sale_price"], 300000)
        self.assertEqual(c["prior_sale_price"], 260000)
        self.assertEqual(c["flip_length_days"], 120)

    def test_haversine_one_degree_latitude(self):
        self.assertAlmostEqual(bd.haversine_miles(0, 0, 1, 0), 69.1, delta=0.2)

    def test_missing_coordinates_give_no_distance(self):
        s = {"lat": None, "lon": None}
        c = bd.normalize_comp(comp_prop(1), s)
        self.assertIsNone(c["distance_miles"])


class SaleTypeFilter(unittest.TestCase):
    def test_quitclaim_and_foreclosure_removed(self):
        cs = [
            {"sale_price": 300000, "sqft": 1500, "sale_type": "Quit Claim Deed Resale"},
            {"sale_price": 300000, "sqft": 1500, "sale_type": "Foreclosure Auction Deed"},
            {"sale_price": 300000, "sqft": 1500, "sale_type": "Warranty Deed Resale"},
            {"sale_price": 300000, "sqft": 1500, "sale_type": "Corporate Deed"},  # "reo" must not match inside words
        ]
        kept = v.filter_comps(cs, CFG)
        self.assertEqual(len(kept), 2)


class PipelineTests(unittest.TestCase):
    def run_pipeline(self, comps_by_radius, rentcast=290000):
        post, calls = fake_post(comps_by_radius)
        client = bd.BatchDataClient("token", CFG, post=post)
        result = pipeline.run_valuation(ADDRESS, ANSWERS, CFG, client, rentcast_high=rentcast,
                                        today=date(2026, 11, 26))
        return result, calls

    def test_stops_at_first_radius_when_enough_comps(self):
        comps = [comp_prop(i) for i in range(6)]
        result, calls = self.run_pipeline({0.5: comps})
        self.assertEqual(calls["search"], [0.5])
        self.assertEqual(result["ds_arv"], 300000)
        self.assertEqual(result["ds_arv_confidence"], "High")

    def test_expands_radius_when_too_few_comps(self):
        result, calls = self.run_pipeline({0.5: [comp_prop(1)], 1.0: [comp_prop(i) for i in range(4)]})
        self.assertEqual(calls["search"], [0.5, 1.0])
        self.assertEqual(result["ds_comp_count"], 4)

    def test_no_comps_anywhere_is_data_error(self):
        result, calls = self.run_pipeline({})
        self.assertEqual(calls["search"], [0.5, 1.0, 2.0])
        self.assertEqual(result["tag"], "ds-dataerror")

    def test_api_failure_is_data_error(self):
        def boom(path, body):
            raise bd.BatchDataError("HTTP 500")
        client = bd.BatchDataClient("token", CFG, post=boom)
        result = pipeline.run_valuation(ADDRESS, ANSWERS, CFG, client, today=date(2026, 11, 26))
        self.assertEqual(result["tag"], "ds-dataerror")
        self.assertIn("HTTP 500", result["reason"])

    def test_default_config_holds_for_review(self):
        comps = [comp_prop(i) for i in range(6)]
        result, _ = self.run_pipeline({0.5: comps})
        self.assertEqual(result["tag"], "ds-review")
        self.assertTrue(result["held_for_review"])


if __name__ == "__main__":
    unittest.main(verbosity=2)