import os
import unittest

os.environ["WEBHOOK_SECRET"] = "test-secret"

from fastapi.testclient import TestClient

import batchdata_client as bd
import ghl_client
import service
import store as store_mod
import valuation as v
from test_batchdata_client import SUBJECT_PROP, comp_prop

CFG = v.load_config()
HEADERS = {"X-Webhook-Secret": "test-secret"}
PAYLOAD = {
    "contact_id": "abc123", "address": "1037 S Paxon St", "city": "Philadelphia",
    "state": "PA", "zip": "19143", "roof": "Replace", "hvac": "Good", "kitchen": "Dated",
    "baths": "Updated", "major_issues": "No", "systems_issues": "No", "occupancy": "Vacant",
    "mortgage_balance": "$90,000", "asking_price": "145,000",
}


class FakeGHLTransport:
    def __init__(self):
        self.calls = []

    def __call__(self, method, path, json=None):
        self.calls.append((method, path, json))
        if method == "GET" and path.endswith("/customFields"):
            return {"customFields": [{"id": f"id_{k}", "fieldKey": f"contact.{k}"}
                                     for k in CFG["ghl_fields"].values()]}
        return {}


class FakeStore:
    def __init__(self, used=0):
        self.used, self.saved = used, []

    def rentcast_calls_this_month(self):
        return self.used

    def check(self):
        return {"configured": True, "status": 200}

    def save_run(self, entry):
        self.saved.append(entry)
        return True


class GHLClientTests(unittest.TestCase):
    def test_update_maps_keys_to_ids_and_skips_none(self):
        t = FakeGHLTransport()
        c = ghl_client.GHLClient("tok", "loc1", request=t)
        c.update_fields("c1", {"ds_arv": 300000, "ds_mao": None, "ds_route": "Review"})
        put = [x for x in t.calls if x[0] == "PUT"][0]
        self.assertEqual(put[1], "/contacts/c1")
        self.assertEqual(put[2]["customFields"],
                         [{"id": "id_ds_arv", "field_value": 300000},
                          {"id": "id_ds_route", "field_value": "Review"}])

    def test_unknown_field_raises(self):
        c = ghl_client.GHLClient("tok", "loc1", request=FakeGHLTransport())
        with self.assertRaises(ghl_client.GHLError):
            c.update_fields("c1", {"ds_not_real": 1})

    def test_routing_tag_adds_new_then_removes_old(self):
        t = FakeGHLTransport()
        c = ghl_client.GHLClient("tok", "loc1", request=t)
        c.set_routing_tag("c1", "ds-review", ["ds-review", "ds-nurture", "ds-creative"])
        self.assertEqual(t.calls[0], ("POST", "/contacts/c1/tags", {"tags": ["ds-review"]}))
        self.assertEqual(t.calls[1], ("DELETE", "/contacts/c1/tags", {"tags": ["ds-nurture", "ds-creative"]}))


class StoreTests(unittest.TestCase):
    def test_scrub_removes_owner_data(self):
        raw = [{"path": "/x", "response": {"results": {"properties": [
            {"address": {"city": "X"}, "owner": {"fullName": "A B"}, "demographics": {"income": 1},
             "sale": {"lastSale": {"price": 1}}}]}}}]
        clean = store_mod.scrub_raw(raw)
        p = clean[0]["response"]["results"]["properties"][0]
        self.assertNotIn("owner", p)
        self.assertNotIn("demographics", p)
        self.assertIn("sale", p)
        self.assertIn("owner", raw[0]["response"]["results"]["properties"][0])  # original untouched

    def test_count_reads_content_range_header(self):
        class R:
            status_code = 206
            headers = {"content-range": "0-0/37"}
            text = ""
        s = store_mod.Store("https://x.supabase.co", "key", request=lambda *a, **k: R())
        self.assertEqual(s.rentcast_calls_this_month(), 37)

    def test_key_header_style(self):
        old_style = store_mod.Store("https://x.supabase.co", "eyJabc")._headers()
        new_style = store_mod.Store("https://x.supabase.co", "sb_secret_abc")._headers()
        self.assertIn("Authorization", old_style)
        self.assertNotIn("Authorization", new_style)
        self.assertEqual(new_style["apikey"], "sb_secret_abc")

    def test_check_reports_status_without_the_key(self):
        class R:
            status_code = 404
            headers = {}
            text = '{"message":"relation does not exist"}'
        s = store_mod.Store("https://abc.supabase.co", "sb_secret_hidden", request=lambda *a, **k: R())
        out = s.check()
        self.assertEqual(out["status"], 404)
        self.assertEqual(out["url_host"], "abc.supabase.co")
        self.assertEqual(out["key_style"], "sb_secret")
        self.assertNotIn("sb_secret_hidden", str(out))

    def test_check_when_not_configured(self):
        out = store_mod.Store("", "").check()
        self.assertFalse(out["configured"])

    def test_count_none_on_error(self):
        class R:
            status_code = 500
            headers = {}
            text = "boom"
        s = store_mod.Store("https://x.supabase.co", "key", request=lambda *a, **k: R())
        self.assertIsNone(s.rentcast_calls_this_month())

    def test_save_posts_row_without_owner_data(self):
        sent = {}

        class R:
            status_code = 201
            headers = {}
            text = ""

        def fake(method, url, **kw):
            sent.update(method=method, url=url, json=kw.get("json"))
            return R()

        s = store_mod.Store("https://x.supabase.co", "key", request=fake)
        ok = s.save_run({"contact_id": "c1", "inputs": {}, "result": {}, "write_status": "dry_run",
                         "rentcast_called": True,
                         "raw_api_responses": [{"path": "/x", "response": {"results": {"properties": [
                             {"owner": {"fullName": "A"}}]}}}]})
        self.assertTrue(ok)
        self.assertTrue(sent["url"].endswith("/rest/v1/valuation_runs"))
        self.assertNotIn("owner", sent["json"]["raw_api_responses"][0]["response"]["results"]["properties"][0])


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.ghl_transport = FakeGHLTransport()
        self.store = FakeStore(used=10)
        self.rentcast_calls = []

        def fake_post(path, body):
            if "lookup" in path:
                return {"results": {"properties": [SUBJECT_PROP]}}
            return {"results": {"properties": [comp_prop(i) for i in range(6)]}}

        def fake_rentcast(address_text):
            self.rentcast_calls.append(address_text)
            return 290000

        self.deps = {
            "cfg": CFG,
            "bd": bd.BatchDataClient("t", CFG, post=fake_post),
            "ghl": ghl_client.GHLClient("t", "loc1", request=self.ghl_transport),
            "rentcast_enabled": True,
            "rentcast": fake_rentcast,
            "store": self.store,
        }
        service.build_deps = lambda: self.deps
        self.client = TestClient(service.app)

    def test_root_and_health_are_public(self):
        self.assertEqual(self.client.get("/").json()["status"], "running")
        self.assertTrue(self.client.get("/health").json()["ok"])

    def test_rejects_bad_secret(self):
        r = self.client.post("/valuate", json=PAYLOAD, headers={"X-Webhook-Secret": "nope"})
        self.assertEqual(r.status_code, 401)

    def test_rejects_missing_fields(self):
        bad = dict(PAYLOAD)
        del bad["zip"]
        r = self.client.post("/valuate", json=bad, headers=HEADERS)
        self.assertEqual(r.status_code, 400)

    def test_dry_run_writes_nothing_to_ghl_but_saves_the_run(self):
        os.environ["DRY_RUN"] = "true"
        r = self.client.post("/valuate", json=PAYLOAD, headers=HEADERS)
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(body["write_status"], "dry_run")
        self.assertEqual(body["result"]["ds_arv"], 300000)
        self.assertEqual(self.ghl_transport.calls, [])
        self.assertEqual(len(self.store.saved), 1)
        self.assertTrue(self.store.saved[0]["rentcast_called"])

    def test_live_mode_writes_fields_and_review_tag(self):
        os.environ["DRY_RUN"] = "false"
        try:
            r = self.client.post("/valuate", json=PAYLOAD, headers=HEADERS)
        finally:
            os.environ["DRY_RUN"] = "true"
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["write_status"], "written")
        methods = [c[0] for c in self.ghl_transport.calls]
        self.assertEqual(methods, ["GET", "PUT", "POST", "DELETE"])
        tag_call = [c for c in self.ghl_transport.calls if c[0] == "POST"][0]
        self.assertEqual(tag_call[2], {"tags": ["ds-review"]})  # review-only mode holds everything

    def test_ghl_failure_returns_502(self):
        os.environ["DRY_RUN"] = "false"

        def boom(method, path, json=None):
            raise ghl_client.GHLError("HTTP 401")

        self.deps["ghl"] = ghl_client.GHLClient("t", "loc1", request=boom)
        try:
            r = self.client.post("/valuate", json=PAYLOAD, headers=HEADERS)
        finally:
            os.environ["DRY_RUN"] = "true"
        self.assertEqual(r.status_code, 502)

    def test_diagnose_needs_secret_and_hides_values(self):
        self.assertEqual(self.client.get("/diagnose").status_code, 401)
        r = self.client.get("/diagnose", headers=HEADERS)
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertIn("env_present", body)
        self.assertTrue(all(isinstance(v, bool) for v in body["env_present"].values()))
        self.assertNotIn("test-secret", r.text)

    # ---- RentCast cap ----
    def test_rentcast_skipped_when_monthly_limit_reached(self):
        self.store.used = 50
        r = self.client.post("/valuate", json=PAYLOAD, headers=HEADERS)
        body = r.json()
        self.assertEqual(self.rentcast_calls, [])
        self.assertFalse(body["rentcast"]["called"])
        self.assertIn("limit", body["rentcast"]["note"])
        self.assertEqual(body["result"]["ds_arv_confidence"], "Low")  # no cross-check -> Low
        self.assertFalse(self.store.saved[0]["rentcast_called"])

    def test_rentcast_skipped_when_usage_unknown(self):
        self.store.used = None
        self.client.post("/valuate", json=PAYLOAD, headers=HEADERS)
        self.assertEqual(self.rentcast_calls, [])

    def test_rentcast_not_used_when_no_comps(self):
        self.deps["bd"] = bd.BatchDataClient(
            "t", CFG, post=lambda path, body: {"results": {"properties": [SUBJECT_PROP] if "lookup" in path else []}})
        r = self.client.post("/valuate", json=PAYLOAD, headers=HEADERS)
        self.assertEqual(self.rentcast_calls, [])
        self.assertEqual(r.json()["result"]["tag"], "ds-dataerror")

    def test_warning_note_near_the_limit(self):
        self.store.used = 46
        body = self.client.post("/valuate", json=PAYLOAD, headers=HEADERS).json()
        self.assertTrue(body["rentcast"]["called"])
        self.assertEqual(body["rentcast"]["used_this_month"], 47)
        self.assertIn("47 of 50", body["rentcast"]["note"])

    def test_usage_endpoint_needs_secret_and_reports_count(self):
        self.assertEqual(self.client.get("/usage").status_code, 401)
        r = self.client.get("/usage", headers=HEADERS)
        self.assertEqual(r.json(), {"rentcast_used_this_month": 10, "rentcast_limit": 50})

    # ---- GHL payload shapes ----
    GHL_STANDARD = {"contact_id": "abc123", "first_name": "Test", "address1": "9 Owner Mail St",
                    "city": "Dallas", "state": "TX", "postal_code": "75201"}

    def test_ghl_label_style_keys_in_custom_data(self):
        payload = dict(self.GHL_STANDARD, customData={
            "Contact.ID": "abc123",
            "Contact.Custom Fields.Property Address": "1037 S Paxon St, Philadelphia, PA 19143",
            "Contact.Custom Fields.Seller Property Address": "",
            "Contact.Custom Fields.Roof Condition": "Replace",
            "Contact.Custom Fields.HVAC Condition": "Good",
            "Contact.Custom Fields.Kitchen Condition": "Dated",
            "contact.bath condition": "Updated",
            "contact.major issues": "No",
            "Contact.Custom Fields.Systems Issues": "No",
            "contact.current occupancy": "Vacant",
            "Contact.Custom Fields.Mortgage Balance": "$90,000",
            "contact.asking price": "145,000",
        })
        r = self.client.post("/valuate", json=payload, headers=HEADERS)
        self.assertEqual(r.status_code, 200)
        saved = self.store.saved[0]["inputs"]
        self.assertEqual(saved["address"]["city"], "Philadelphia")   # property city, not the owner's Dallas
        self.assertEqual(saved["answers"]["roof"], "Replace")
        self.assertEqual(saved["answers"]["baths"], "Updated")
        self.assertEqual(saved["answers"]["occupancy"], "Vacant")
        self.assertEqual(saved["answers"]["asking_price"], 145000)

    def test_plain_keys_in_custom_data(self):
        payload = dict(self.GHL_STANDARD, customData={k: v for k, v in PAYLOAD.items() if k != "contact_id"})
        payload["customData"]["property_address"] = "1037 S Paxon St, Philadelphia, PA 19143"
        for k in ("address", "city", "state", "zip"):
            payload["customData"].pop(k, None)
        self.assertEqual(self.client.post("/valuate", json=payload, headers=HEADERS).status_code, 200)

    def test_top_level_flat_keys_still_work(self):
        payload = {k: v for k, v in PAYLOAD.items() if k not in ("address", "city", "state", "zip")}
        payload["property_address"] = "1037 S Paxon St, Philadelphia, PA 19143"
        self.assertEqual(self.client.post("/valuate", json=payload, headers=HEADERS).status_code, 200)

    def test_owner_mailing_address_is_never_used_as_the_property(self):
        r = self.client.post("/valuate", json=dict(self.GHL_STANDARD), headers=HEADERS)
        self.assertEqual(r.status_code, 400)
        self.assertIn("Missing fields", r.json()["detail"])
        self.assertIn("Received keys", r.json()["detail"])

    def test_normalize_payload_unit(self):
        out = service.normalize_payload({"contact_id": "x", "city": "Dallas",
                                         "customData": {"Contact.ID": "x", "contact.bath condition": "Dated"}})
        self.assertEqual(out, {"contact_id": "x", "baths": "Dated"})

    # ---- parsing ----
    def test_money_strings_are_parsed(self):
        self.assertEqual(service.parse_money("$90,000"), 90000.0)
        self.assertEqual(service.parse_money("145,000"), 145000.0)
        self.assertIsNone(service.parse_money(""))
        self.assertIsNone(service.parse_money(None))

    def test_combined_property_address_is_parsed(self):
        self.assertEqual(service.parse_property_address("1423 Mentor Ave, Dallas, TX 75216"),
                         {"street": "1423 Mentor Ave", "city": "Dallas", "state": "TX", "zip": "75216"})
        self.assertEqual(service.parse_property_address("2907 Foreman St, Dallas, tx 75210-1234")["zip"], "75210")
        self.assertIsNone(service.parse_property_address("somewhere in Dallas"))

    def test_endpoint_accepts_combined_address(self):
        payload = {k: v for k, v in PAYLOAD.items() if k not in ("address", "city", "state", "zip")}
        payload["property_address"] = "1037 S Paxon St, Philadelphia, PA 19143"
        self.assertEqual(self.client.post("/valuate", json=payload, headers=HEADERS).status_code, 200)

    def test_unreadable_combined_address_returns_400(self):
        payload = {k: v for k, v in PAYLOAD.items() if k not in ("address", "city", "state", "zip")}
        payload["property_address"] = "not an address"
        self.assertEqual(self.client.post("/valuate", json=payload, headers=HEADERS).status_code, 400)

    def test_falls_back_to_seller_property_address(self):
        payload = {k: v for k, v in PAYLOAD.items() if k not in ("address", "city", "state", "zip")}
        payload["property_address"] = ""
        payload["seller_property_address"] = "1037 S Paxon St, Philadelphia, PA 19143"
        self.assertEqual(self.client.post("/valuate", json=payload, headers=HEADERS).status_code, 200)


if __name__ == "__main__":
    unittest.main(verbosity=2)