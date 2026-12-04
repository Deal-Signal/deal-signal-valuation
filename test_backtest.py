import os
import tempfile
import unittest

import backtest as bt
import batchdata_client as bdc
import valuation as v
from test_batchdata_client import SUBJECT_PROP, comp_prop

CFG = v.load_config()


def fake_client():
    def post(path, body):
        if "lookup" in path:
            return {"results": {"properties": [SUBJECT_PROP]}}
        return {"results": {"properties": [comp_prop(i) for i in range(6)]}}  # ARV = 300,000
    return bdc.BatchDataClient("t", CFG, post=post)


def write_csv(text):
    f = tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False, encoding="utf-8")
    f.write(text)
    f.close()
    return f.name


HEADER = "street,city,state,zip,actual_resale_price,actual_purchase_price,roof,hvac,kitchen,baths,major_issues,systems_issues,mortgage_balance,asking_price\n"


class BacktestTests(unittest.TestCase):
    def test_load_deals_parses_money_and_answers(self):
        path = write_csv(HEADER + '1 A St,Philadelphia,pa,19143,"$330,000","$200,000",Replace,Good,Dated,Updated,No,No,90000,145000\n')
        d = bt.load_deals(path)[0]
        self.assertEqual(d["address"]["state"], "PA")
        self.assertEqual(d["actual_resale"], 330000)
        self.assertEqual(d["answers"]["roof"], "Replace")
        self.assertEqual(d["answers"]["asking_price"], 145000)
        os.unlink(path)

    def test_missing_required_column_value_raises(self):
        path = write_csv(HEADER + "1 A St,Philadelphia,PA,,330000,,,,,,,,,\n")
        with self.assertRaises(ValueError):
            bt.load_deals(path)
        os.unlink(path)

    def test_error_math_and_summary(self):
        path = write_csv(HEADER +
                         "1 A St,Philadelphia,PA,19143,330000,,,,,,,,,\n"
                         "2 B St,Philadelphia,PA,19143,300000,,,,,,,,,\n")
        rows = bt.run_backtest(bt.load_deals(path), CFG, fake_client())
        self.assertEqual(rows[0]["system_arv"], 300000)
        self.assertEqual(rows[0]["error_pct"], -9.1)   # (300000-330000)/330000
        self.assertEqual(rows[1]["error_pct"], 0.0)
        s = bt.summarize(rows)
        self.assertEqual(s["with_arv"], 2)
        self.assertEqual(s["within_10_pct"], 2)
        self.assertEqual(s["median_abs_error_pct"], 4.5)
        self.assertEqual(s["bias_pct"], -4.5)
        os.unlink(path)

    def test_mao_compared_with_actual_purchase(self):
        path = write_csv(HEADER + "1 A St,Philadelphia,PA,19143,330000,100000,Replace,Good,Dated,Updated,No,No,90000,145000\n")
        row = bt.run_backtest(bt.load_deals(path), CFG, fake_client())[0]
        self.assertEqual(row["mao"], 132300)
        self.assertEqual(row["mao_vs_actual_purchase_pct"], 32.3)
        os.unlink(path)

    def test_one_failing_deal_does_not_stop_the_batch(self):
        path = write_csv(HEADER + "1 A St,Philadelphia,PA,19143,330000,,,,,,,,,\n2 B St,Philadelphia,PA,19143,300000,,,,,,,,,\n")
        calls = {"n": 0}

        def post(p, body):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("boom")
            if "lookup" in p:
                return {"results": {"properties": [SUBJECT_PROP]}}
            return {"results": {"properties": [comp_prop(i) for i in range(6)]}}

        rows = bt.run_backtest(bt.load_deals(path), CFG, bdc.BatchDataClient("t", CFG, post=post))
        self.assertIn("Script error", rows[0]["reason"])
        self.assertEqual(rows[1]["system_arv"], 300000)
        os.unlink(path)

    def test_rentcast_only_used_when_requested(self):
        path = write_csv(HEADER + "1 A St,Philadelphia,PA,19143,330000,,,,,,,,,\n")
        used = []
        bt.run_backtest(bt.load_deals(path), CFG, fake_client(), rentcast_for=lambda t: used.append(t) or 290000)
        self.assertEqual(len(used), 1)
        used.clear()
        bt.run_backtest(bt.load_deals(path), CFG, fake_client())
        self.assertEqual(used, [])
        os.unlink(path)


if __name__ == "__main__":
    unittest.main(verbosity=2)