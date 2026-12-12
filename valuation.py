"""Deal Signal valuation logic: comps -> ARV -> repairs -> MAO -> confidence -> routing.

Pure functions. No API calls and no GHL calls. Every number comes from
deal_signal_config.json, so Maurice's changes never need a code change.

Assumptions to verify against real BatchData data (sandbox data is fake):
  * flip_length_days: BatchData's sale.flipLength is treated as DAYS.
  * Missing confidence inputs (RentCast, BatchData score, distance) count as Low.
  * Missing roof/HVAC/kitchen/bath/issue answers route to Review (not in the spec).
"""
import json
import math
import os
from datetime import date

REQUIRED_ANSWERS = ["roof", "hvac", "kitchen", "baths", "major_issues", "systems_issues"]


def load_config(path=None):
    path = path or os.path.join(os.path.dirname(os.path.abspath(__file__)), "deal_signal_config.json")
    with open(path, encoding="utf-8") as f:
        return json.load(f)


# ---------- small helpers ----------
def _norm(value):
    if value is None:
        return None
    s = str(value).strip().lower().replace("_", " ").replace("-", " ")
    return " ".join(s.split()) or None


def _yes(value):
    v = _norm(value)
    if v is None:
        return None
    return v in ("yes", "y", "true", "1")


def _percentile(values, pct):
    s = sorted(values)
    if len(s) == 1:
        return s[0]
    k = (len(s) - 1) * pct
    lo, hi = math.floor(k), math.ceil(k)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def _median(values):
    return _percentile(values, 0.5)


def _money(x):
    return None if x is None else round(x, 2)


# ---------- comps ----------

def _is_banned_sale_type(sale_type, banned):
    """True if the deed/sale type text names a non-arm's-length sale (quitclaim, family,
    foreclosure, REO, auction). Short keywords must match a whole word."""
    s = _norm(sale_type)
    if not s:
        return False
    compact, tokens = s.replace(" ", ""), set(s.split())
    for kw in banned:
        k = (kw or "").replace(" ", "")
        if not k:
            continue
        if len(k) <= 3:
            if k in tokens:
                return True
        elif k in compact:
            return True
    return False

def _parse_date(text):
    try:
        return date.fromisoformat(str(text)[:10])
    except (ValueError, TypeError):
        return None


def filter_comps(comps, cfg, today=None):
    """Drop comps that are unusable, non-arm's-length, too far away or sold too long ago.
    BatchData is asked for the right radius and dates, but we check again here so one
    ignored parameter can never put a distant or ancient comp into the ARV."""
    c = cfg["comps"]
    today = today or date.today()
    max_radius = max(c["radius_miles_steps"])
    banned = {_norm(t) for t in c["exclude_sale_types"]}
    kept = []
    for comp in comps:
        price, sqft = comp.get("sale_price"), comp.get("sqft")
        if not price or not sqft or sqft <= 0:
            continue
        if price < c["exclude_sale_price_under"]:
            continue
        if _is_banned_sale_type(comp.get("sale_type"), banned):
            continue
        dist = comp.get("distance_miles")
        if dist is not None and dist > max_radius:
            continue
        sold = _parse_date(comp.get("sale_date"))
        if sold is not None and (today - sold).days > c["sold_within_days"]:
            continue
        kept.append(dict(comp, ppsf=price / sqft))
    return kept


def mark_renovated(comps, cfg):
    """A comp is renovated if it is a flip (resold within 12 months at a higher price)
    or its price per sq ft is in the top 25% of the filtered set."""
    if not comps:
        return []
    c = cfg["comps"]
    top_cut = _percentile([x["ppsf"] for x in comps], c["top_ppsf_percentile"])
    max_flip_days = c["flip_resale_within_months"] * 30.5
    out = []
    for comp in comps:
        flip_days = comp.get("flip_length_days")
        prior = comp.get("prior_sale_price")
        is_flip = (
            flip_days is not None
            and flip_days <= max_flip_days
            and (prior is None or comp["sale_price"] > prior)
        )
        is_top = comp["ppsf"] >= top_cut
        out.append(dict(comp, is_flip=is_flip, is_top=is_top, renovated=is_flip or is_top))
    return out


def calc_arv(renovated_comps, subject_sqft):
    return _median([c["ppsf"] for c in renovated_comps]) * subject_sqft


# ---------- confidence ----------
def _level(value, high_ok, med_ok):
    if value is None:
        return 0  # missing counts as Low
    if high_ok(value):
        return 2
    if med_ok(value):
        return 1
    return 0


def confidence_level(count, furthest_miles, variance, bd_score, cfg):
    """The deal takes the lowest level it meets on any column."""
    h, m = cfg["confidence"]["high"], cfg["confidence"]["medium"]
    levels = [
        _level(count, lambda v: v >= h["min_comps"], lambda v: v >= m["min_comps"]),
        _level(furthest_miles, lambda v: v <= h["max_distance_miles"], lambda v: v <= m["max_distance_miles"]),
        _level(variance, lambda v: v <= h["max_variance"], lambda v: v <= m["max_variance"]),
        _level(bd_score, lambda v: v >= h["min_batchdata_score"], lambda v: v >= m["min_batchdata_score"]),
    ]
    return ["Low", "Medium", "High"][min(levels)]


# ---------- repairs ----------
def repair_tier(answers):
    k, b = _norm(answers.get("kitchen")), _norm(answers.get("baths"))
    systems = _yes(answers.get("systems_issues"))
    if k == "full redo" and b == "full redo" and systems:
        return "full_gut"
    if k == "full redo" or b == "full redo" or systems:
        return "heavy"
    if k == "dated" or b == "dated":
        return "medium"
    return "light"


def calc_repairs(subject_sqft, answers, cfg):
    r = cfg["repairs"]
    tier = repair_tier(answers)
    adders = 0
    for item in ("roof", "hvac"):
        key = (_norm(answers.get(item)) or "").replace(" ", "_")
        adders += r["adders"][item].get(key, 0)
    total = (subject_sqft * r["rate_per_sqft"][tier] + adders) * (1 + cfg["offer"]["contingency"])
    return tier, round(total, 2)


# ---------- offer ----------
def calc_offer(arv, repairs, cfg, county=None):
    o = cfg["offer"]
    pct = o["arv_percentage_county_overrides"].get(county, o["arv_percentage"])
    mao = arv * pct - repairs - o["wholesale_fee"]
    opening = None
    if mao > 0:
        step = o["opening_offer_round_down_to"]
        opening = math.floor(round(mao * o["opening_offer_factor"], 6) / step) * step
    return round(mao, 2), opening


# ---------- main entry ----------
def valuate(subject, comps, answers, rentcast_high, batchdata_score, cfg, api_error=None, today=None):
    """subject: {sqft, property_type, county(optional)}
    comps: [{address, sale_price, sqft, sale_date, distance_miles, sale_type, flip_length_days, prior_sale_price}]
    answers: roof, hvac, kitchen, baths, major_issues, systems_issues, occupancy, mortgage_balance, asking_price
    Returns the GHL field values, the computed route, and the final tag."""
    tags, rt = cfg["tags"], cfg["routing"]
    today = today or date.today()
    res = {
        "ds_arv": None, "ds_arv_confidence": None, "ds_comp_count": 0, "ds_comps_summary": "",
        "ds_rentcast_high": rentcast_high, "ds_variance_pct": None, "ds_repair_tier": None,
        "ds_repair_estimate": None, "ds_mao": None, "ds_opening_offer": None,
        "ds_route": None, "ds_valuation_date": today.isoformat(),
        "tag": None, "reason": None, "ds_review_reason": None, "held_for_review": False,
    }

    def finish(route, tag, reason):
        res["ds_route"], res["reason"] = route, reason
        res["ds_review_reason"] = reason
        res["tag"] = tag
        mode = cfg["mode"]
        needs_approval = mode["review_only"] or (
            route in ("Auto-offer", "Negotiate") and not mode["auto_offer_enabled"]
        )
        if tag != tags["data_error"] and needs_approval and tag != tags["review"]:
            res["tag"], res["held_for_review"] = tags["review"], True
        return res

    # Rule 1: data errors
    if api_error:
        return finish("Review", tags["data_error"], f"API error: {api_error}")
    if not subject.get("sqft"):
        return finish("Review", tags["data_error"], "Subject square footage missing")
    usable = filter_comps(comps or [], cfg, today)
    if not usable:
        return finish("Review", tags["data_error"], "No usable comps returned")
    marked = mark_renovated(usable, cfg)
    renov = [c for c in marked if c["renovated"]]
    if not renov:
        return finish("Review", tags["data_error"], "No renovated comps found")

    # ARV, variance, confidence
    arv = calc_arv(renov, subject["sqft"])
    res["ds_arv"], res["ds_comp_count"] = _money(arv), len(renov)
    variance = abs(arv - rentcast_high) / arv if rentcast_high else None
    res["ds_variance_pct"] = None if variance is None else round(variance * 100, 1)
    furthest = None
    dists = [c.get("distance_miles") for c in renov]
    if all(d is not None for d in dists):
        furthest = max(dists)
    conf = confidence_level(len(renov), furthest, variance, batchdata_score, cfg)
    res["ds_arv_confidence"] = conf
    res["ds_comps_summary"] = "\n".join(
        f"{c.get('address')} | {c.get('sale_date')} | ${c['sale_price']:,.0f} | "
        f"${c['ppsf']:,.0f}/sqft | {c.get('distance_miles')} mi | {'flip' if c['is_flip'] else 'top 25%'}"
        for c in renov
    )

    # Rule 2: property type
    ptype = (_norm(subject.get("property_type")) or "").replace(" ", "_")
    allowed = set(rt["allowed_property_types"]) | {"sfr", "singlefamily"}
    if ptype not in allowed:
        return finish("Review", tags["review"], f"Not single-family ({subject.get('property_type')})")

    # Missing condition answers (not in the spec; cannot estimate repairs without them)
    missing = [k for k in REQUIRED_ANSWERS if _norm(answers.get(k)) is None]
    if missing:
        return finish("Review", tags["review"], f"Missing answers: {', '.join(missing)}")

    # Rule 3: structural / fire / water / mold
    if _yes(answers.get("major_issues")):
        return finish("Review", tags["review"], "Structural, fire, water or mold issue reported")

    tier, repairs = calc_repairs(subject["sqft"], answers, cfg)
    mao, opening = calc_offer(arv, repairs, cfg, subject.get("county"))
    res.update(ds_repair_tier=tier, ds_repair_estimate=repairs, ds_mao=mao, ds_opening_offer=opening)

    asking = answers.get("asking_price")
    mortgage = answers.get("mortgage_balance")

    # Rule 4
    if conf == "Low":
        return finish("Review", tags["review"], "ARV confidence is Low")
    # Rule 5
    if repairs > rt["repairs_over_arv_pct_review"] * arv:
        return finish("Review", tags["review"], "Repairs over 40% of ARV")
    # Rule 6
    if arv < rt["buy_box_min_arv"] or arv > rt["buy_box_max_arv"]:
        return finish("Review", tags["review"], "ARV outside the buy box")
    # Rule 7
    if mortgage is not None and mortgage > mao:
        return finish("Creative", tags["creative"], "Mortgage balance over MAO")
    # Rule 8
    if mao <= 0 or (asking is not None and asking > mao * (1 + rt["nurture_if_asking_over_mao_pct"])):
        return finish("Nurture", tags["nurture"], "MAO at or below 0, or asking more than 30% above MAO")
    # Rule 9
    if conf == "Medium":
        return finish("Review", tags["review"], "ARV confidence is Medium")
    # Rules 10, 10b (Maurice: 15-30% above MAO goes to review), 11 (confidence is High here)
    if asking is None or asking <= mao:
        return finish("Auto-offer", tags["auto_offer"], "High confidence, asking at or below MAO")
    if asking <= mao * (1 + rt["negotiate_if_asking_over_mao_up_to_pct"]):
        return finish("Negotiate", tags["negotiate"], "High confidence, asking up to 15% above MAO")
    return finish("Review", tags["review"], "High confidence, asking 15-30% above MAO")