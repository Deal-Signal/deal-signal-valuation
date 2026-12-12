"""run_valuation(): address + seller answers -> GHL-ready result.

Steps: look up the subject, pull comps (expanding the radius 0.5 -> 1.0 -> 2.0 miles until
there are enough renovated comps), then hand everything to valuation.valuate().
RentCast is optional for now; with no value the confidence column counts as Low.
"""
import valuation
from batchdata_client import BatchDataError


def find_comps(client, address, subject, cfg, today=None):
    comps = []
    for radius in cfg["comps"]["radius_miles_steps"]:
        comps = client.search_comps(address, subject, radius)
        usable = valuation.filter_comps(comps, cfg, today)
        renovated = [c for c in valuation.mark_renovated(usable, cfg) if c["renovated"]]
        if len(renovated) >= cfg["comps"]["min_comps"]:
            break
    return comps


def run_valuation(address, answers, cfg, client, rentcast_high=None, rentcast_fn=None, today=None):
    """address: {street, city, state, zip}; answers: roof, hvac, kitchen, baths,
    major_issues, systems_issues, occupancy, mortgage_balance, asking_price."""
    try:
        subject = client.lookup_subject(address)
        comps = find_comps(client, address, subject, cfg, today)
    except BatchDataError as e:
        return valuation.valuate({}, [], answers, rentcast_high, None, cfg, api_error=str(e), today=today)
    # RentCast is called only after BatchData found comps, so bad addresses don't use up
    # the monthly RentCast allowance.
    if rentcast_fn is not None and comps:
        rentcast_high = rentcast_fn()
    return valuation.valuate(
        subject, comps, answers, rentcast_high, subject.get("confidence_score"), cfg, today=today
    )