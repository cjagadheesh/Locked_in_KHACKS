"""What would change: preview, errors-that-matter alerts and the Correction Impact Proof. Writes nothing."""
from core.reasons import group_points, month_name
from core.scanner import scan


def with_change(records, record_id, changes):
    """A corrected copy; the originals are untouched."""
    if record_id not in {r["record_id"] for r in records}:
        raise KeyError(record_id)
    return [{**r, **changes, "version": r.get("version", 1) + 1} if r["record_id"] == record_id else dict(r)
            for r in records]


def shown_actions(result):
    return [a["id"] for a in result["recs"]["actions"][:3]]


def effects(old, new):
    points = None
    if old["credit"]["total_logit"] is not None and new["credit"]["total_logit"] is not None:
        points = sum(t["points"] for t in new["credit"]["terms"]) - sum(t["points"] for t in old["credit"]["terms"])
    return [
        {"decision_type": "credit", "old_outcome": old["credit"]["outcome"], "new_outcome": new["credit"]["outcome"],
         "points_change": points},
        {"decision_type": "risk", "old_outcome": old["risk"]["outcome"], "new_outcome": new["risk"]["outcome"]},
        {"decision_type": "recs", "old_outcome": old["recs"]["outcome"], "new_outcome": new["recs"]["outcome"],
         "old_actions": shown_actions(old["recs"]), "new_actions": shown_actions(new["recs"])},
    ]


def alerts(engine, records, limit, account_id):
    """One entry per scanner candidate, priced against every decision that used the record."""
    policy = engine.policy["credit"]
    found = scan(records)
    if not found:
        return []
    current = engine.credit(records, limit, account_id)
    out = []
    for hit in found:
        hypothesis = policy["repair_hypotheses"].get(hit["rule"])
        entry = {"rule": hit["rule"], "record_id": hit["record_id"], "record_version": hit["version"],
                 "month": hit["month"], "hypothesis": hypothesis, "effects": [], "alert_class": "no_estimate"}
        month = month_name(hit["month"])
        if hypothesis:
            what_if = engine.credit(with_change(records, hit["record_id"], hypothesis), limit, account_id)
            entry["effects"] = effects(current, what_if)
            credit, risk, recs = entry["effects"]
            material = (any(e["old_outcome"] != e["new_outcome"] for e in (credit, risk))
                        or recs["old_actions"] != recs["new_actions"]
                        or abs(credit["points_change"] or 0) >= policy["materiality_points"])
            entry["alert_class"] = "material" if material else "minor"
            entry["title"] = {"en": f"Possible error that matters: {month}" if material else
                              f"Please check {month}", "ta": None}
            message = (f"Your payment in {month} appears to cover the previous bill, but the month is reported "
                       "as paid late. Only a reviewer can confirm whether this is an error.")
            if credit["old_outcome"] != credit["new_outcome"]:
                message += (f" If it is, your credit outcome would change from {credit['old_outcome']} to "
                            f"{credit['new_outcome']}.")
            if risk["old_outcome"] != risk["new_outcome"]:
                message += f" Your risk tier would change from {risk['old_outcome']} to {risk['new_outcome']}."
        else:
            entry["title"] = {"en": f"Please check {month}", "ta": None}
            message = f"Unusual balance in {month}: the bill is negative and the month is reported late."
        entry["message"] = {"en": message, "ta": None}
        out.append(entry)
    order = {"material": 0, "minor": 1, "no_estimate": 2}
    return sorted(out, key=lambda a: order[a["alert_class"]])


def proof(old, new, months):
    """Diff of two credit bundles. months: the corrected records' "YYYY-MM", oldest first."""
    before = {t["term"]: t for t in old["credit"]["terms"]}
    terms = [{"term": t["term"], "group": t["group"], "old_points": before[t["term"]]["points"],
              "new_points": t["points"], "delta": t["points"] - before[t["term"]]["points"]}
             for t in new["credit"]["terms"]]
    old_groups, new_groups = group_points(old["credit"]["terms"]), group_points(new["credit"]["terms"])
    group, delta = max(((g, new_groups[g] - old_groups[g]) for g in new_groups), key=lambda x: abs(x[1]))
    a, b = old["credit"]["outcome"], new["credit"]["outcome"]
    r0, r1 = old["risk"]["risk"], new["risk"]["risk"]
    sentence = f"Correcting {' and '.join(month_name(m) for m in months)} changed {group} by {delta:+.1f} points. "
    if a != b:
        sentence += f"Your credit recommendation moved from {a} to {b}, "
    else:
        adverse = [g for g, v in sorted(new_groups.items(), key=lambda kv: -kv[1]) if v > 0]
        sentence += (f"Your credit recommendation is unchanged at {a}"
                     + (f"; the largest remaining reason is {adverse[0]}, " if adverse else ", "))
    sentence += (f"and your illustrative expected loss went from NT$ {r0['el']:,.0f} to NT$ {r1['el']:,.0f} "
                 f"(risk tier: {r0['tier']} to {r1['tier']}).")
    total = lambda bundle: sum(t["points"] for t in bundle["credit"]["terms"]) + bundle["credit"]["start_points"]
    return {"sentence": {"en": sentence, "ta": None},
            "credit": {"terms": terms, "old_total_points": total(old), "new_total_points": total(new),
                       "old_outcome": a, "new_outcome": b},
            "risk": {"old": r0, "new": r1},
            "recs": {"old": shown_actions(old["recs"]), "new": shown_actions(new["recs"])}}
