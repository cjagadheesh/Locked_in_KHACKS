"""Template sentences chosen by code from fact values (plan §10). English only: Tamil needs native review."""
import calendar

from core.multiplicity import CREDIT_GROUPS

FRAUD_GROUPS = {
    "Identity and contact": ["name_email_similarity", "email_is_free", "phone_home_valid",
                             "phone_mobile_valid", "date_of_birth_distinct_emails_4w"],
    "Address history": ["prev_address_months_count", "current_address_months_count", "housing_status"],
    "Application velocity": ["velocity_6h", "velocity_24h", "velocity_4w", "zip_count_4w",
                             "bank_branch_count_8w", "days_since_request"],
    "Device and session": ["device_os", "keep_alive_session", "session_length_in_minutes",
                           "device_distinct_emails_8w", "foreign_request", "source"],
    "Account and product": ["payment_type", "has_other_cards", "bank_months_count", "proposed_credit_limit",
                            "intended_balcon_amount"],
}
FIELD_LABELS = {
    "name_email_similarity": "Similarity of name and email address",
    "email_is_free": "Free email provider", "phone_home_valid": "Home phone marked valid",
    "phone_mobile_valid": "Mobile phone marked valid",
    "date_of_birth_distinct_emails_4w": "Emails seen with this date of birth in 4 weeks",
    "prev_address_months_count": "Months at previous address",
    "current_address_months_count": "Months at current address", "housing_status": "Housing status code",
    "velocity_6h": "Applications per hour, last 6 hours", "velocity_24h": "Applications per hour, last 24 hours",
    "velocity_4w": "Applications per hour, last 4 weeks", "zip_count_4w": "Applications from this postcode in 4 weeks",
    "bank_branch_count_8w": "Applications at this branch in 8 weeks", "days_since_request": "Days since request",
    "device_os": "Device operating system", "keep_alive_session": "Stay-signed-in chosen",
    "session_length_in_minutes": "Session length in minutes",
    "device_distinct_emails_8w": "Emails used on this device in 8 weeks", "foreign_request": "Request from abroad",
    "source": "Application channel", "payment_type": "Payment plan code", "has_other_cards": "Has other cards",
    "bank_months_count": "Months with previous bank account", "proposed_credit_limit": "Requested credit limit",
    "intended_balcon_amount": "Intended balance transfer amount",
}
DISCLAIMER = ("These points add up to your total. They show how strongly each factor was associated with the "
              "outcome in past data. They do not prove that the factor caused anything.")


def month_name(month):
    return f"{calendar.month_name[int(month[5:7])]} {month[:4]}"


def group_points(terms):
    totals = {}
    for t in terms:
        totals[t["group"]] = totals.get(t["group"], 0.0) + t["points"]
    return totals


def top_reason_ids(prefix, terms):
    """Up to three groups that raise the result, then the one that lowers it most."""
    totals = group_points(terms)
    slug = lambda g: f"{prefix}.{g.lower().replace(' ', '_')}"
    ids = [slug(g) for g, v in sorted(totals.items(), key=lambda kv: -kv[1]) if v > 0][:3]
    helpful = [g for g, v in sorted(totals.items(), key=lambda kv: kv[1]) if v < 0]
    return ids + ([slug(helpful[0])] if helpful else [])


def _credit_sentence(group, inputs, records):
    value = {i["name"]: i["value"] for i in inputs}
    if group == "Payment history":
        late = [month_name(r["month"]) for r in records if r["status"] >= 1]
        if late:
            verb = "was" if len(late) == 1 else "were"
            return f"{len(late)} of your last 6 months {verb} reported as paid late ({', '.join(late)})."
        return "None of your last 6 months was reported as paid late."
    if group == "Balance use":
        return (f"Your latest bill used {value['util_latest']:.0%} of your credit limit "
                f"(six-month average {value['util_avg_6m']:.0%}).")
    if group == "Repayment amount":
        ratio = value["pay_to_bill_5m"]
        if ratio is None:
            return "There is no earlier bill to compare your payments with."
        return f"Over the last five months your payments were {ratio:.0%} of the amounts billed."
    return f"Your credit limit is NT$ {value['credit_limit']:,.0f}."


def reason_rows(result, records=None):
    """Statement reasons for a scored credit or fraud result."""
    rows = []
    totals = group_points(result["terms"])
    groups = CREDIT_GROUPS if result["decision_type"] == "credit" else FRAUD_GROUPS
    by_slug = {g.lower().replace(" ", "_"): g for g in groups}
    for reason_id in result["reason_ids"]:
        group = by_slug[reason_id.split(".", 1)[1]]
        raises = totals[group] > 0
        terms = [t for t in result["terms"] if t["group"] == group]
        if result["decision_type"] == "credit":
            text = _credit_sentence(group, result["inputs"], records)
        else:
            strongest = (max if raises else min)(terms, key=lambda t: t["points"])["term"]
            seen = "more" if raises else "less"
            text = (f"{FIELD_LABELS[strongest]}: a value like yours was seen {seen} often in applications that "
                    "turned out to be fraud. That is a signal, not an accusation.")
        rows.append({"reason_id": reason_id, "group": group, "direction": "raises" if raises else "lowers",
                     "text": {"en": text, "ta": None},
                     "source_ids": sorted({s for t in terms for s in t["source_ids"]})})
    return rows


def policy_line(result):
    d, outcome, rule = result["decision_type"], result["outcome"], result["rule_fired"]
    lines = {
        "C0": "Recommendation: Review, because an essential record is missing.",
        "C1": "Recommendation: Approve, because the estimated risk is below the Review threshold.",
        "C2": "Recommendation: Review, because the estimated risk is between the two thresholds.",
        "C3": "Recommendation: Decline, because the estimated risk is at or above the Decline threshold. "
              "An officer must confirm it.",
        "X0": "Outcome: Verify, because an essential field is missing.",
        "X1": "Outcome: Allow, because the signal score is below the Verify threshold.",
        "X2": "Outcome: Verify (an extra check), because the signal score is at or above the Verify threshold.",
        "X3": "Outcome: Hold for a quick identity check, because the signal score is at or above the Hold "
              "threshold. This is not an accusation.",
    }
    if d == "risk":
        if result["risk"] is None:
            return "Risk was not assessed because an essential record is missing."
        r = result["risk"]
        return (f"Illustrative expected loss: a {r['pd']:.0%} chance of missed payment next month x assumed "
                f"{r['lgd']:.0%} loss x NT$ {r['ead']:,.0f} exposure = NT$ {r['el']:,.0f} ({outcome} tier).")
    if d == "recs":
        return "Suggestions are estimates under our model. They never change your past records."
    if result["kind"] == "human":
        return f"Human decision: {outcome}."
    return lines.get(rule, f"Outcome: {outcome}.")
