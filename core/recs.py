"""Suggested actions as forward scenarios (plan §8.11). Past records are never changed."""

ESTIMATE_LABEL = ("Estimated by our model for the next 3 months if you do this from now on, compared with "
                  "carrying on as now. Your past records do not change. It is not a promise.")


def _next_month(month):
    year, m = int(month[:4]), int(month[5:7])
    return f"{year + (m == 12)}-{1 if m == 12 else m + 1:02d}"


def scenario_months(records, limit, action, catalogue):
    """Three hypothetical months. action None is the baseline: carry on as in the latest month."""
    latest, before = records[-1], records[-2]
    share = min(max(latest["paid"] / before["bill"], 0), 5) if before["bill"] > 0 else None
    months, previous, month = [], latest, latest["month"]
    for _ in range(3):
        month = _next_month(month)
        row = {"record_id": f"hyp-{month}", "month": month, "status": latest["status"], "bill": latest["bill"],
               "paid": latest["paid"], "version": 0}
        owed = max(previous["bill"], 0)
        if action == "A1":
            row["status"], row["paid"] = 0, max(latest["paid"], catalogue["minimum_due"] * owed)
        elif action == "A2":
            row["bill"] = min(latest["bill"], catalogue["utilisation_target"] * limit)
            row["paid"] = share * owed if share is not None else latest["paid"]
        elif action == "A3":
            row["paid"] = owed
        months.append(row)
        previous = row
    return months


def validate_months(before, months):
    previous = before
    for row in months:
        if row["paid"] < 0 or not -2 <= row["status"] <= 8:
            return False
        if row["status"] <= 0 and row["paid"] == 0 and previous["bill"] > 0:
            return False  # "not late" with nothing paid on a positive bill is not a credible month
        previous = row
    return True


def recommend(records, limit, features, band, tier, score, catalogue):
    """score(records) -> (total_points, band). features: {name: value} of the real records."""
    util, delay, ratio = features["util_latest"], features["delay_latest"], features["pay_to_bill_5m"]
    has_bill = any(r["bill"] > 0 for r in records[:5])
    rules = {
        "A1": (delay >= 1, f"Your latest month was reported {delay} month(s) late."),
        "A2": (util > 0.30, f"Your balance is {util:.0%} of your limit."),
        "A3": ((ratio < 1.0) if ratio is not None else has_bill,
               f"Your payments were {ratio:.0%} of the amounts billed." if ratio is not None else
               "You have a bill with no payment to compare."),
        "A4": (util > 0.80 and delay <= 1, f"Your balance is {util:.0%} of your limit."),
        "A5": (band == "Decline" or features["max_delay_6m"] >= 3,
               "Your recommendation is Decline." if band == "Decline" else
               f"A payment was {features['max_delay_6m']} months late."),
        "A6": (band == "Approve" and tier == "Low", "You are approved and your risk tier is Low."),
    }
    base = scenario_months(records, limit, None, catalogue)
    base_ok = validate_months(records[-1], base)
    base_points, base_band = score(records[3:] + base) if base_ok else (None, None)

    def item(action, estimate=None, outcome=None, months=None):
        return {"id": action, "title": {"en": catalogue["actions"][action], "ta": None},
                "suitability": {"en": rules[action][1], "ta": None}, "estimated_points_change": estimate,
                "estimated_outcome_change": outcome,
                "estimate_label": ESTIMATE_LABEL if estimate is not None else None,
                "scenario": [{k: m[k] for k in ("month", "status", "bill", "paid")} for m in months]
                if months else None}

    estimated, unestimated = [], []
    for action in ("A1", "A2", "A3"):
        if not rules[action][0]:
            continue
        months = scenario_months(records, limit, action, catalogue)
        if not (base_ok and validate_months(records[-1], months)):
            unestimated.append(item(action))
            continue
        points, new_band = score(records[3:] + months)
        change = points - base_points
        if change <= -catalogue["materiality_points"]:
            estimated.append(item(action, change, new_band if new_band != base_band else None, months))
    estimated.sort(key=lambda a: a["estimated_points_change"])  # stable: ties keep catalogue order

    ranked = [item("A5")] if rules["A5"][0] else []
    ranked += estimated + unestimated + [item(a) for a in ("A4", "A6") if rules[a][0]]
    return {"baseline_valid": base_ok, "actions": [{**a, "rank": n} for n, a in enumerate(ranked, 1)]}
