"""Credit band and cross-model disagreement check (plan F27). Pure Python.

Disagreement never means a model is wrong: two similarly accurate models differ, so a person decides.
"""

CREDIT_GROUPS = {
    "Payment history": ["late_months_6m", "late_months_3m", "max_delay_6m", "delay_latest", "no_use_months"],
    "Balance use": ["util_latest", "util_avg_6m"],
    "Repayment amount": ["pay_to_bill_5m"],
    "Credit limit": ["credit_limit"],
}


def credit_band(pd_value, policy):
    """Equality goes to the stricter outcome."""
    if pd_value >= policy["decline_pd"]:
        return "Decline"
    return "Review" if pd_value >= policy["review_pd"] else "Approve"


def compare_models(pd_primary, pd_second, terms_primary, terms_second, policy):
    """terms_*: {feature: calibrated logit contribution}. Both PDs must be calibrated."""
    primary, second = credit_band(pd_primary, policy), credit_band(pd_second, policy)
    result = {"policy_version": policy["version"], "primary_band": primary, "second_band": second,
              "robust": primary == second, "human_review": primary != second}
    if primary != second:
        rows = [{"group": group,
                 "primary": sum(terms_primary[f] for f in features),
                 "second": sum(terms_second[f] for f in features)}
                for group, features in CREDIT_GROUPS.items()]
        result["group_differences"] = sorted(rows, key=lambda r: -abs(r["primary"] - r["second"]))
    return result
