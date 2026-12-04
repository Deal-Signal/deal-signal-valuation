"""Back-test the valuation on past deals with known resale prices.

Usage (in the venv):
    python backtest.py --deals deals.csv --limit 3          # try 3 deals first
    python backtest.py --deals deals.csv                    # all deals
    python backtest.py --deals deals.csv --rentcast         # also use RentCast (1 check per deal)

deals.csv columns (header row required; see backtest_template.csv):
    street, city, state, zip, actual_resale_price           <- required
    roof, hvac, kitchen, baths, major_issues, systems_issues, mortgage_balance, asking_price,
    actual_purchase_price                                   <- optional

The condition answers (roof ... systems_issues) are only needed to test MAO and routing.
Without them the ARV is still calculated and compared with the real resale price.

Cost warning: every deal makes real BatchData calls (billed per record on a production token).
Start with --limit 3. RentCast is OFF by default to save the free monthly allowance.
"""
import argparse
import csv
import os
import statistics
import time

from dotenv import load_dotenv

import pipeline
import valuation
from batchdata_client import BatchDataClient
from rentcast_client import price_range_high

REQUIRED = ("street", "city", "state", "zip", "actual_resale_price")
ANSWER_COLS = ("roof", "hvac", "kitchen", "baths", "major_issues", "systems_issues")


def _num(x):
    if x is None:
        return None
    s = str(x).strip().replace("$", "").replace(",", "")
    try:
        return float(s) if s else None
    except ValueError:
        return None


def load_deals(path):
    with open(path, newline="", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    deals = []
    for i, raw in enumerate(rows, start=2):
        r = {(k or "").strip().lower(): (v or "").strip() for k, v in raw.items()}
        for col in REQUIRED:
            if not r.get(col):
                raise ValueError(f"Row {i}: missing '{col}'")
        if _num(r["actual_resale_price"]) is None:
            raise ValueError(f"Row {i}: actual_resale_price is not a number")
        deals.append({
            "address": {"street": r["street"], "city": r["city"], "state": r["state"].upper(), "zip": r["zip"]},
            "answers": {
                **{c: r.get(c) or None for c in ANSWER_COLS},
                "occupancy": r.get("occupancy") or None,
                "mortgage_balance": _num(r.get("mortgage_balance")),
                "asking_price": _num(r.get("asking_price")),
            },
            "actual_resale": _num(r["actual_resale_price"]),
            "actual_purchase": _num(r.get("actual_purchase_price")),
        })
    return deals


def run_backtest(deals, cfg, client, rentcast_for=None, pause=0.0):
    rows = []
    for d in deals:
        a = d["address"]
        text = f"{a['street']}, {a['city']}, {a['state']} {a['zip']}"
        row = {"address": text, "actual_resale": d["actual_resale"], "actual_purchase": d["actual_purchase"]}
        try:
            fn = (lambda t=text: rentcast_for(t)) if rentcast_for else None
            res = pipeline.run_valuation(a, d["answers"], cfg, client, rentcast_fn=fn)
            arv = res.get("ds_arv")
            err = None if not arv else (arv - d["actual_resale"]) / d["actual_resale"] * 100
            mao = res.get("ds_mao")
            mao_gap = None
            if mao is not None and d["actual_purchase"]:
                mao_gap = (mao - d["actual_purchase"]) / d["actual_purchase"] * 100
            row.update(
                system_arv=arv, error_pct=None if err is None else round(err, 1),
                abs_error_pct=None if err is None else round(abs(err), 1),
                confidence=res.get("ds_arv_confidence"), comp_count=res.get("ds_comp_count"),
                rentcast_high=res.get("ds_rentcast_high"), repairs=res.get("ds_repair_estimate"),
                mao=mao, opening_offer=res.get("ds_opening_offer"),
                mao_vs_actual_purchase_pct=None if mao_gap is None else round(mao_gap, 1),
                route=res.get("ds_route"), tag=res.get("tag"), reason=res.get("reason"),
            )
        except Exception as e:  # keep going so one bad row doesn't stop the batch
            row.update(reason=f"Script error: {e}")
        rows.append(row)
        if pause:
            time.sleep(pause)
    return rows


def summarize(rows):
    errs = [r["error_pct"] for r in rows if r.get("error_pct") is not None]
    abs_errs = [abs(e) for e in errs]
    out = {
        "deals": len(rows),
        "with_arv": len(errs),
        "median_abs_error_pct": round(statistics.median(abs_errs), 1) if abs_errs else None,
        "bias_pct": round(statistics.mean(errs), 1) if errs else None,  # negative = system too low
        "within_10_pct": sum(1 for e in abs_errs if e <= 10),
        "within_15_pct": sum(1 for e in abs_errs if e <= 15),
        "by_confidence": {},
        "by_route": {},
        "no_arv": [r["address"] for r in rows if r.get("error_pct") is None],
    }
    for r in rows:
        for key, col in (("by_confidence", "confidence"), ("by_route", "route")):
            v = r.get(col) or "none"
            out[key][v] = out[key].get(v, 0) + 1
    return out


def write_csv(rows, path):
    cols = ["address", "actual_resale", "system_arv", "error_pct", "abs_error_pct", "confidence",
            "comp_count", "rentcast_high", "repairs", "mao", "opening_offer", "actual_purchase",
            "mao_vs_actual_purchase_pct", "route", "tag", "reason"]
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def main():
    load_dotenv()
    ap = argparse.ArgumentParser()
    ap.add_argument("--deals", required=True)
    ap.add_argument("--out", default="backtest_results.csv")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--rentcast", action="store_true", help="use RentCast (1 check per deal)")
    args = ap.parse_args()

    cfg = valuation.load_config()
    deals = load_deals(args.deals)
    if args.limit:
        deals = deals[: args.limit]
    client = BatchDataClient(os.getenv("BATCHDATA_API_TOKEN"), cfg)
    rc_key = os.getenv("RENTCAST_API_KEY")
    rentcast_for = (lambda t: price_range_high(t, rc_key)) if args.rentcast else None
    if args.rentcast:
        print(f"RentCast ON: this will use {len(deals)} of your 50 monthly checks.")

    rows = run_backtest(deals, cfg, client, rentcast_for, pause=1.0)
    write_csv(rows, args.out)
    s = summarize(rows)
    print(f"\nDeals: {s['deals']}  with an ARV: {s['with_arv']}")
    print(f"Median error: {s['median_abs_error_pct']}%   Bias: {s['bias_pct']}% (negative = system too low)")
    print(f"Within 10%: {s['within_10_pct']}   Within 15%: {s['within_15_pct']}")
    print(f"Confidence: {s['by_confidence']}")
    print(f"Routes: {s['by_route']}")
    if s["no_arv"]:
        print("No ARV for:", "; ".join(s["no_arv"]))
    print(f"\nFull results saved to {args.out}")


if __name__ == "__main__":
    main()