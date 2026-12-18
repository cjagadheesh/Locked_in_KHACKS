"""The eight read-only tools. Each returns facts; code picks a template for each from its value."""
import json

from core.scanner import scan

# a fact renders with template "{kind}.{value}"
LABELS = {"credit": "credit", "risk": "risk tier", "recs": "suggestions", "fraud": "application check"}


def fact(fact_id, kind, value, **values):
    return {"id": fact_id, "kind": kind, "value": value, "values": values}


class Context:
    def __init__(self, service, conn, person, decision_type, month):
        self.service, self.conn, self.person, self.kind, self.month = service, conn, person, decision_type, month
        row = service.current(conn, person["case_id"], decision_type)
        self.row = row
        self.result = json.loads(row["result_json"]) if row else None
        self.inputs = service.inputs_for(conn, person)

    def alerts(self):
        return [self.service.alert_view(a) for a in self.conn.execute(
            "SELECT * FROM alert WHERE case_id = ? AND status IN ('open','disputed')", (self.person["case_id"],))]


def explain_decision(c):
    d, outcome = c.row["decision_id"], c.result["outcome"]
    if c.kind == "risk":
        r = c.result["risk"]
        out = [fact(d, "outcome.risk", "tier", tier=r["tier"], el=r["el"]) if r
               else fact(d, "outcome.risk", "missing")]
    elif c.kind == "recs":
        out = [fact(d, "outcome.recs", "listed")]
    else:
        released = c.kind == "fraud" and outcome == "Hold" and not c.service.still_held(c.conn, c.row)
        out = [fact(d, f"outcome.{c.kind}", "WasHeld" if released else outcome)]
        if c.kind == 'credit' and c.result.get('second_opinion'):
            out.append(fact(d + '.models', 'models', 'compared', primary=outcome,
                            second=c.result['second_opinion']['band']))
        out += [fact(f"{d}.{r['reason_id']}", "fraud_reason" if c.kind == "fraud" else "reason",
                     r["direction"], text=r["text"]["en"])
                for r in c.service.why(c.conn, c.row, c.result, c.inputs)["reasons"]]
    acted = c.service.human_on(c.conn, c.row)
    if acted:
        out.append(fact(f"{d}.human", "human", "acted", outcome=json.loads(acted["result_json"])["outcome"]))
    return out


def show_records(c):
    if "records" not in c.inputs:
        return [fact(c.person["case_id"], "record", "not_applicable")]
    return [fact(r["record_id"], "record", "late" if r["status"] >= 1 else "on_time", month=r["month"],
                 bill=r["bill"], paid=r["paid"])
            for r in c.inputs["records"] if c.month in (None, r["month"])]


def check_errors(c):
    hits = [h for h in scan(c.inputs.get("records", [])) if c.month in (None, h["month"])]
    return ([fact(h["record_id"], "check", h["rule"], month=h["month"]) for h in hits]
            or [fact(c.person["case_id"], "check", "none")])


def my_alerts(c):
    out = []
    for a in c.alerts():
        if c.month not in (None, a["month"]):
            continue
        out.append(fact(a["alert_id"], "alert", a["alert_class"], month=a["month"]))
        out += [fact(f"{a['alert_id']}.{e['decision_type']}", "change", "outcome", type=LABELS[e["decision_type"]],
                     old=e["old_outcome"], new=e["new_outcome"])
                for e in a["effects"] if e["decision_type"] != "recs" and e["old_outcome"] != e["new_outcome"]]
    return out or [fact(c.person["case_id"], "alert", "none")]


def bias_check(c):
    out = []
    for check in c.service.bias(c.person, "credit" if c.kind in ("credit", "risk", "recs") else "fraud"):
        mine = next(r for r in check["rows"] if r["group"] == check["your_group"])
        values = dict(attribute=check["attribute"], group=mine["group"], n=mine["n"])
        if mine["sufficient"]:
            values |= dict(measure=check["measure"].lower(), rate=mine["rate"])
        out.append(fact(f"{c.row['decision_id']}.bias.{check['attribute']}", "bias",
                        "rate" if mine["sufficient"] else "insufficient", **values))
    return out


def policy_info(c):
    name = {"fraud": "fraud", "recs": "recs"}.get(c.kind, "credit")
    p, fact_id = c.service.engine.policy[name], f"policy.{c.kind}.{c.service.engine.policy_sha[name]}"
    if c.kind == "credit":
        return [fact(fact_id, "policy", "credit", version=p["version"], review=p["review_pd"], decline=p["decline_pd"])]
    if c.kind == "fraud":
        return [fact(fact_id, "policy", "fraud", version=p["version"], verify=p["verify_p"], hold=p["hold_p"])]
    if c.kind == "risk":
        return [fact(fact_id, "policy", "risk", lgd=p["lgd"], ccf=p["ccf"])]
    return [fact(fact_id, "policy", "recs")]


def how_to_contest(c):
    d = c.row["decision_id"]
    if c.kind in ("credit", "risk"):
        out = [fact(d, "contest", "record")]
        ask = c.kind == "risk" and not c.service.tier_reviewed(c.conn, d)
        return out + ([fact(f"{d}.tier", "contest", "tier")] if ask else [])
    if c.service.still_held(c.conn, c.row):
        return [fact(d, "contest", "identity")]
    if c.kind == "recs":  # suggestions come from the records, so that is what can be disputed
        return [fact(d, "contest", "record")]
    return [fact(d, "contest", "none")]


def suggest_actions(c):
    recs = c.service.current(c.conn, c.person["case_id"], "recs")
    if not recs:
        return [fact(c.person["case_id"], "action", "none")]
    actions = c.service.why(c.conn, recs, json.loads(recs["result_json"]), c.inputs)["actions"]
    return ([fact(f"{recs['decision_id']}.{a['id']}", "action", "listed", rank=n, title=a["title"]["en"])
             for n, a in enumerate(actions, 1)] or [fact(recs["decision_id"], "action", "none")])


RUN = {f.__name__: f for f in (explain_decision, show_records, check_errors, my_alerts, bias_check, policy_info,
                               how_to_contest, suggest_actions)}
