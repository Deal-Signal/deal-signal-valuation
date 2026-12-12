import copy
import unittest
from datetime import date, timedelta

import valuation as v

CFG = v.load_config()


def live_cfg():
    """Config with review-only and the approval hold switched off, to see the raw routes."""
    c = copy.deepcopy(CFG)
    c["mode"]["review_only"] = False
    c["mode"]["auto_offer_enabled"] = True
    return c


def comps(n=6, ppsf=200, dist=0.3, flip=True):
    out = []
    for i in range(n):
        sqft = 1500
        out.append({
            "address": f"{100 + i} Test St",
            "sale_price": ppsf * sqft,
            "sqft": sqft,
            "sale_date": (date.today() - timedelta(days=30)).isoformat(),
            "distance_miles": dist,
            "sale_type": "arms_length",
            "flip_length_days": 120 if flip else None,
            "prior_sale_price": ppsf * sqft - 40000 if flip else None,
        })
    return out


SUBJECT = {"sqft": 1500, "property_type": "single_family"}
ANSWERS = {  # matches the spec's worked example: Medium tier + roof replace
    "roof": "Replace", "hvac": "Good", "kitchen": "Dated", "baths": "Updated",
    "major_issues": "No", "systems_issues": "No", "occupancy": "Vacant",
    "mortgage_balance": 90000, "asking_price": 145000,
}


def run(cfg=None, subject=None, cs=None, answers=None, rc=290000, score=80, api_error=None):
    return v.valuate(subject or SUBJECT, cs if cs is not None else comps(), answers or ANSWERS,
                     rc, score, cfg or live_cfg(), api_error=api_error, today=date(2026, 11, 26))


class SpecWorkedExample(unittest.TestCase):
    def test_numbers_match_spec(self):
        r = run()
        self.assertEqual(r["ds_arv"], 300000)
        self.assertEqual(r["ds_repair_tier"], "medium")
        self.assertEqual(r["ds_repair_estimate"], 62700)
        self.assertEqual(r["ds_mao"], 132300)
        self.assertEqual(r["ds_opening_offer"], 119000)
        self.assertEqual(r["ds_arv_confidence"], "High")
        self.assertEqual(r["ds_route"], "Negotiate")  # asking 145,000 is 9.6% above MAO


class Routing(unittest.TestCase):
    def test_auto_offer_when_asking_below_mao(self):
        a = dict(ANSWERS, asking_price=120000)
        self.assertEqual(run(answers=a)["ds_route"], "Auto-offer")

    def test_no_asking_price_is_auto_offer(self):
        a = dict(ANSWERS, asking_price=None)
        self.assertEqual(run(answers=a)["ds_route"], "Auto-offer")

    def test_gap_15_to_30_percent_goes_to_review(self):
        a = dict(ANSWERS, asking_price=132300 * 1.20)
        r = run(answers=a)
        self.assertEqual(r["ds_route"], "Review")
        self.assertEqual(r["tag"], "ds-review")

    def test_over_30_percent_is_nurture(self):
        a = dict(ANSWERS, asking_price=132300 * 1.40)
        self.assertEqual(run(answers=a)["ds_route"], "Nurture")

    def test_mortgage_over_mao_is_creative(self):
        a = dict(ANSWERS, mortgage_balance=200000)
        r = run(answers=a)
        self.assertEqual(r["ds_route"], "Creative")
        self.assertEqual(r["tag"], "ds-creative")

    def test_major_issues_force_review(self):
        a = dict(ANSWERS, major_issues="Yes")
        r = run(answers=a)
        self.assertEqual(r["ds_route"], "Review")
        self.assertIsNone(r["ds_mao"])

    def test_not_single_family_is_review(self):
        s = dict(SUBJECT, property_type="condo")
        self.assertEqual(run(subject=s)["ds_route"], "Review")

    def test_no_comps_is_data_error(self):
        r = run(cs=[])
        self.assertEqual(r["tag"], "ds-dataerror")

    def test_api_error_is_data_error(self):
        r = run(api_error="timeout")
        self.assertEqual(r["tag"], "ds-dataerror")

    def test_arv_outside_buy_box(self):
        cs = comps(ppsf=30)  # ARV 45,000, under 60,000
        a = dict(ANSWERS, mortgage_balance=0)
        self.assertEqual(run(cs=cs, answers=a, rc=44000)["ds_route"], "Review")

    def test_reason_is_saved_for_ghl(self):
        r = run(answers=dict(ANSWERS, major_issues="Yes"))
        self.assertIn("Structural", r["ds_review_reason"])
        self.assertEqual(r["ds_review_reason"], r["reason"])

    def test_missing_answer_is_review(self):
        a = dict(ANSWERS, roof=None)
        r = run(answers=a)
        self.assertEqual(r["ds_route"], "Review")
        self.assertIn("roof", r["reason"])


class Confidence(unittest.TestCase):
    def test_medium_when_far_comps(self):
        r = run(cs=comps(dist=0.8))
        self.assertEqual(r["ds_arv_confidence"], "Medium")
        self.assertEqual(r["ds_route"], "Review")

    def test_low_when_rentcast_disagrees(self):
        r = run(rc=200000)  # 33% variance
        self.assertEqual(r["ds_arv_confidence"], "Low")

    def test_missing_rentcast_counts_as_low(self):
        r = run(rc=None)
        self.assertEqual(r["ds_arv_confidence"], "Low")

    def test_few_comps_is_low(self):
        r = run(cs=comps(n=2))
        self.assertEqual(r["ds_arv_confidence"], "Low")


class Modes(unittest.TestCase):
    def test_review_only_holds_everything(self):
        r = run(cfg=CFG)  # default config: review_only true
        self.assertEqual(r["ds_route"], "Negotiate")  # what it would have done
        self.assertEqual(r["tag"], "ds-review")       # what actually gets applied
        self.assertTrue(r["held_for_review"])

    def test_data_error_keeps_its_own_tag_in_review_only(self):
        r = run(cfg=CFG, cs=[])
        self.assertEqual(r["tag"], "ds-dataerror")


class Comps(unittest.TestCase):
    def test_non_arms_length_removed(self):
        cs = comps()
        cs[0]["sale_type"] = "quitclaim"
        cs[1]["sale_price"] = 5000
        self.assertEqual(len(v.filter_comps(cs, CFG)), 4)

    def test_far_and_old_comps_are_rejected(self):
        cs = comps()
        cs[0]["distance_miles"] = 689.6                 # too far
        cs[1]["sale_date"] = "1912-03-26T03:02:26.0Z"    # far too old
        cs[2]["distance_miles"] = None                   # unknown distance is kept
        kept = v.filter_comps(cs, CFG)
        self.assertEqual(len(kept), 4)
        self.assertNotIn(cs[0]["address"], [c["address"] for c in kept])
        self.assertNotIn(cs[1]["address"], [c["address"] for c in kept])

    def test_top_quartile_counts_as_renovated(self):
        cs = comps(n=8, flip=False)
        for i, c in enumerate(cs):
            c["sale_price"] = (150 + i * 10) * c["sqft"]
        marked = v.mark_renovated(v.filter_comps(cs, CFG), CFG)
        renovated = [c for c in marked if c["renovated"]]
        self.assertEqual(len(renovated), 2)

    def test_arv_pct_county_override(self):
        c = live_cfg()
        c["offer"]["arv_percentage_county_overrides"] = {"Delaware": 0.65}
        mao, _ = v.calc_offer(300000, 62700, c, county="Delaware")
        self.assertEqual(mao, 300000 * 0.65 - 62700 - 15000)


class RepairTiers(unittest.TestCase):
    def test_tiers(self):
        t = v.repair_tier
        self.assertEqual(t({"kitchen": "Updated", "baths": "Updated", "systems_issues": "No"}), "light")
        self.assertEqual(t({"kitchen": "Dated", "baths": "Updated", "systems_issues": "No"}), "medium")
        self.assertEqual(t({"kitchen": "Updated", "baths": "Updated", "systems_issues": "Yes"}), "heavy")
        self.assertEqual(t({"kitchen": "Full redo", "baths": "Updated", "systems_issues": "No"}), "heavy")
        self.assertEqual(t({"kitchen": "Full redo", "baths": "Full redo", "systems_issues": "Yes"}), "full_gut")


if __name__ == "__main__":
    unittest.main(verbosity=2)