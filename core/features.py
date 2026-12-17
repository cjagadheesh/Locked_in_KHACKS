"""Model inputs for credit and fraud (plan §8). Pure Python: no pandas, no numpy.

Each feature is returned as (value, source_ids) so every number can be traced to its facts.
"""

CREDIT_FEATURES = [
    "credit_limit", "late_months_6m", "late_months_3m", "max_delay_6m", "delay_latest",
    "util_latest", "util_avg_6m", "pay_to_bill_5m", "no_use_months",
]

# customer_age, income, employment_status (protected), credit_risk_score (opaque),
# month, fraud_bool and device_fraud_count (constant) are deliberately absent.
FRAUD_INPUTS = [
    "name_email_similarity", "email_is_free", "phone_home_valid", "phone_mobile_valid",
    "date_of_birth_distinct_emails_4w", "prev_address_months_count", "current_address_months_count",
    "housing_status", "velocity_6h", "velocity_24h", "velocity_4w", "zip_count_4w",
    "bank_branch_count_8w", "days_since_request", "device_os", "keep_alive_session",
    "session_length_in_minutes", "device_distinct_emails_8w", "foreign_request", "source",
    "payment_type", "has_other_cards", "bank_months_count", "proposed_credit_limit",
    "intended_balcon_amount",
]
FRAUD_CATEGORICAL = ["housing_status", "device_os", "source", "payment_type"]
_MINUS_ONE_IS_MISSING = {
    "prev_address_months_count", "current_address_months_count", "bank_months_count",
    "session_length_in_minutes", "device_distinct_emails_8w",
}


def _clip(x, low, high):
    return max(low, min(high, x))


def features_credit(records, limit, account_id):
    """records: six monthly dicts (record_id, status, bill, paid), oldest first (t-5 .. t)."""
    if len(records) != 6 or limit <= 0:
        raise ValueError("need six monthly records and a positive limit")
    ids = [r["record_id"] for r in records]
    status = [r["status"] for r in records]
    delay = [max(s, 0) for s in status]

    def counted(start, test):
        hits = [ids[i] for i in range(start, 6) if test(status[i])]
        return len(hits), hits or ids[start:]

    worst = max(delay)
    paid = sum(r["paid"] for r in records[1:])
    owed = sum(max(r["bill"], 0) for r in records[:5])  # a payment covers the previous bill
    return {
        "credit_limit": (limit, [account_id]),
        "late_months_6m": counted(0, lambda s: s >= 1),
        "late_months_3m": counted(3, lambda s: s >= 1),
        "max_delay_6m": (worst, [ids[i] for i in range(6) if delay[i] == worst]),
        "delay_latest": (delay[5], [ids[5]]),
        "util_latest": (_clip(records[5]["bill"] / limit, -1, 3), [ids[5], account_id]),
        "util_avg_6m": (_clip(sum(r["bill"] for r in records) / 6 / limit, -1, 3), ids + [account_id]),
        "pay_to_bill_5m": (_clip(paid / owed, 0, 5) if owed else None, ids),
        "no_use_months": counted(0, lambda s: s == -2),
    }


def features_fraud(application):
    """application: BAF field -> raw value. Missing markers become None."""
    out = {}
    for name in FRAUD_INPUTS:
        value = application.get(name)
        if (name in _MINUS_ONE_IS_MISSING and value == -1) or (
            name == "intended_balcon_amount" and value is not None and value < 0
        ):
            value = None
        out[name] = (value, [name])
    return out
