"""Business rules: decisions, signed records, fact graph, alerts, contests, verify, packets."""
import json, math, secrets
from datetime import date, datetime, timezone
from itertools import zip_longest
from sys import float_info

from api import db, seed
from api.signer import ISSUER_ID
from core.canonical import canonical, digest
from core.change import alerts as find_alerts, effects, proof, with_change
from core.engine import CORE_VERSION, POINTS, SCHEMA_VERSION
from core.multiplicity import CREDIT_GROUPS
from core.reasons import DISCLAIMER, FIELD_LABELS, FRAUD_GROUPS, group_points, policy_line, reason_rows
from core.scanner import scan

CREDIT_TYPES = ["credit", "risk", "recs"]
OVERRIDE_OUTCOMES = {
    "credit": ("Approve", "Review", "Decline"),
    "risk": ("Low", "Medium", "High", "Very high"),
    "fraud": ("Allow", "Verify", "Hold"),
}
OPEN = ("Submitted", "UnderReview", "NeedsEvidence", "Accepted")
RELEASED = "Released after identity check"
STILL_HELD = ("Confirmed: Hold", "Overridden to Hold")


class ApiError(Exception):
    def __init__(self, status, detail):
        super().__init__(detail)
        self.status, self.detail = status, detail


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_id(prefix):
    return f"{prefix}_{secrets.token_hex(6)}"


def day_count(created_at):
    return (date.fromisoformat(now()[:10]) - date.fromisoformat(created_at[:10])).days


def wilson(k, n, z=1.96):
    r, d = k / n, 1 + z * z / n
    mid, half = (r + z * z / (2 * n)) / d, z * math.sqrt(r * (1 - r) / n + z * z / (4 * n * n)) / d
    return [mid - half, mid + half]


def same(a, b):
    """Equal results; numbers may differ by rounding in the last digits."""
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(same(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(map(same, a, b))
    if isinstance(a, float) and isinstance(b, float):
        return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9)
    return type(a) is type(b) and a == b


def text(en):
    return {"en": en, "ta": None}


class Service:
    def __init__(self, engine, signer, db_path):
        self.engine, self.signer, self.db_path = engine, signer, db_path
        self.fault = None  # tests set this to fail a commit half-way

    def connect(self):
        return db.connect(self.db_path)

    def setup(self, personas=True):
        conn = self.connect()
        db.init(conn)
        for key, manifest in self.engine.manifest.items():
            conn.execute("INSERT OR IGNORE INTO model_version VALUES (?,?,?)",
                         (self.engine.model_sha[key], key, json.dumps(manifest)))
        for key, body in self.engine.policy.items():
            conn.execute("INSERT OR IGNORE INTO policy_version VALUES (?,?,?)",
                         (self.engine.policy_sha[key], key, json.dumps(body)))
        if personas and not conn.execute("SELECT 1 FROM person").fetchone():
            with db.transaction(conn):
                seed.seed(conn, now())
            for p in conn.execute("SELECT case_id, dataset FROM person").fetchall():
                self.decide(conn, p["case_id"], CREDIT_TYPES if p["dataset"] == "credit" else ["fraud"])
        conn.close()

    # ------------------------------------------------------------ rows
    def row(self, conn, table, column, value, what):
        found = conn.execute(f"SELECT * FROM {table} WHERE {column} = ?", (value,)).fetchone()
        if not found:
            raise ApiError(404, f"{what} not found")
        return found

    def person(self, conn, case_id):
        return self.row(conn, "person", "case_id", case_id, "case")

    def records(self, conn, case_id):
        rows = conn.execute("SELECT record_id, month, status, bill, paid, version FROM credit_record "
                            "WHERE case_id = ? AND is_current = 1 ORDER BY month", (case_id,))
        return [dict(r) for r in rows]

    def inputs_for(self, conn, person):
        if person["dataset"] == "credit":
            return {"account_id": person["account_id"], "limit": person["credit_limit"],
                    "records": self.records(conn, person["case_id"])}
        app = conn.execute("SELECT * FROM fraud_application WHERE case_id = ? AND is_current = 1",
                           (person["case_id"],)).fetchone()
        return {"application_id": app["application_id"], "application_version": app["version"],
                "application": json.loads(app["fields_json"])}

    def run(self, inputs):
        """Every decision type for these inputs. Scoring, replay and previews all go through here."""
        if "records" in inputs:
            return self.engine.credit(inputs["records"], inputs["limit"], inputs["account_id"])
        return {"fraud": self.engine.fraud(inputs["application"], inputs["application_id"])}

    def current(self, conn, case_id, decision_type):
        return conn.execute("SELECT * FROM decision WHERE case_id = ? AND decision_type = ? AND kind = 'model' "
                            "ORDER BY seq DESC LIMIT 1", (case_id, decision_type)).fetchone()

    def cdr(self, conn, decision_id):
        r = self.row(conn, "cdr", "decision_id", decision_id, "signed record")
        return {"body": json.loads(r["body_canonical"]), "body_canonical": r["body_canonical"],
                "signature": r["signature"], "issuer_key_fp": r["issuer_key_fp"]}

    # ------------------------------------------------------------ writing decisions
    def facts(self, result, inputs):
        """(fact_kind, fact_id, fact_version, [terms]) for everything this decision read."""
        if result["kind"] == "human":
            return []
        used = {}
        for item in result["inputs"]:
            for source in item["source_ids"]:
                used.setdefault(source, []).append(item["name"])
        if "records" in inputs:
            versions = {r["record_id"]: r["version"] for r in inputs["records"]}
            return [("monthly_record" if s in versions else "account_limit", s, versions.get(s, 1), terms)
                    for s, terms in used.items()]
        return [("application_field", s, inputs["application_version"], terms) for s, terms in used.items()]

    def record_decision(self, conn, case_id, result, inputs, bundle_id, parent_id=None):
        """Decision, signed record and fact rows. Call inside a transaction."""
        decision_id, issued = new_id("d"), now()
        facts = self.facts(result, inputs)
        previous = conn.execute("SELECT body_sha256 FROM cdr WHERE case_id = ? ORDER BY seq DESC LIMIT 1",
                                (case_id,)).fetchone()
        body = {"cdr_version": "1", "issuer_id": ISSUER_ID, "issuer_key_fp": self.signer.fingerprint,
                "case_id": case_id, "decision_id": decision_id, "kind": result["kind"],
                "decision_type": result["decision_type"], "outcome": result["outcome"],
                "rule_fired": result["rule_fired"], "policy_version": result["policy_version"],
                "policy_sha256": result["policy_sha256"], "model_sha256": result["model_sha256"],
                "bundle_id": bundle_id, "schema_version": SCHEMA_VERSION, "inputs_digest": digest(inputs),
                "result_digest": digest(result), "fact_refs": sorted(f"{f[1]}@{f[2]}" for f in facts),
                "parent_decision_id": parent_id, "prev_hash": previous["body_sha256"] if previous else None,
                "issued_at": issued}
        signed = canonical(body)
        conn.execute("INSERT INTO decision(decision_id, case_id, decision_type, kind, bundle_id, parent_id, "
                     "inputs_json, result_json, verify_code, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                     (decision_id, case_id, result["decision_type"], result["kind"], bundle_id, parent_id,
                      json.dumps(inputs), json.dumps(result), secrets.token_hex(5).upper(), issued))
        conn.execute("INSERT INTO cdr(decision_id, case_id, body_canonical, body_sha256, prev_hash, signature, "
                     "issuer_key_fp) VALUES (?,?,?,?,?,?,?)",
                     (decision_id, case_id, signed.decode(), digest(body), body["prev_hash"],
                      self.signer.sign(signed), self.signer.fingerprint))
        conn.executemany("INSERT INTO fact_use VALUES (?,?,?,?,?)",
                         [(k, i, v, decision_id, json.dumps(t)) for k, i, v, t in facts])
        return decision_id

    def event(self, conn, contest_id, kind, actor, **detail):
        at = now()
        signature = self.signer.sign(canonical({"contest_id": contest_id, "type": kind, "actor": actor,
                                                "at": at, "detail": detail}))
        conn.execute("INSERT INTO audit_event(contest_id, type, actor, at, detail_json, signature) "
                     "VALUES (?,?,?,?,?,?)", (contest_id, kind, actor, at, json.dumps(detail), signature))

    def score_and_record(self, conn, person, types):
        """Call inside a transaction."""
        inputs = self.inputs_for(conn, person)
        results, bundle = self.run(inputs), new_id("b")
        return [self.record_decision(conn, person["case_id"], results[t], inputs, bundle) for t in types]

    def decide(self, conn, case_id, types):
        person = self.person(conn, case_id)
        allowed = CREDIT_TYPES if person["dataset"] == "credit" else ["fraud"]
        if not set(types) <= set(allowed):
            raise ApiError(400, f"this case supports: {', '.join(allowed)}")
        with db.transaction(conn):
            ids = self.score_and_record(conn, person, [t for t in allowed if t in types])
        self.refresh_alerts(conn, case_id)
        return ids

    # ------------------------------------------------------------ cases from the bank portal
    def import_case(self, conn, actor, body, key):
        """Stores the case and its first decisions together, or nothing."""
        if bool(body["credit"]) == bool(body["fraud"]):
            raise ApiError(400, "send either credit or fraud")
        dataset, request_hash = "credit" if body["credit"] else "fraud", digest(body)
        with db.transaction(conn):
            seen = conn.execute("SELECT * FROM case_import WHERE idempotency_key = ?", (key,)).fetchone()
            if seen:
                if seen["request_hash"] != request_hash:
                    raise ApiError(409, "Idempotency-Key was used for a different request")
                case_id = seen["case_id"]
            else:
                case_id = new_id("c")
                self.store_case(conn, case_id, dataset, body)
                conn.execute("INSERT INTO case_import VALUES (?,?,?,?,?)", (key, request_hash, case_id, actor, now()))
                self.score_and_record(conn, self.person(conn, case_id), CREDIT_TYPES if dataset == "credit" else ["fraud"])
        self.refresh_alerts(conn, case_id)  # also on a repeat, in case the first request stopped before this
        return {"case_id": case_id, "dataset": dataset, "created": not seen}

    def store_case(self, conn, case_id, dataset, body):
        account, limit = None, None
        if dataset == "credit":
            account, limit = body["credit"]["account_id"], body["credit"]["credit_limit"]
            records = sorted(body["credit"]["records"], key=lambda r: r["month"])
            order = [int(r["month"][:4]) * 12 + int(r["month"][5:]) for r in records]
            if order != list(range(order[0], order[0] + 6)):
                raise ApiError(400, "credit needs six consecutive months")
            if conn.execute("SELECT 1 FROM person WHERE account_id = ?", (account,)).fetchone():
                raise ApiError(409, "this account is already imported")
            conn.executemany("INSERT INTO credit_record VALUES (?,?,?,?,?,?,?,1,?)",
                             [(f"{account}-{r['month']}", r["version"], case_id, r["month"], r["status"], r["bill"],
                               r["paid"], now()) for r in records])
        else:
            application = body["fraud"]["application_id"]
            if conn.execute("SELECT 1 FROM fraud_application WHERE application_id = ?", (application,)).fetchone():
                raise ApiError(409, "this application is already imported")
            conn.execute("INSERT INTO fraud_application VALUES (?,1,?,?,1)",
                         (application, case_id, json.dumps(body["fraud"]["fields"])))
        conn.execute("INSERT INTO person VALUES (?,NULL,?,?,?,?,?,?)",
                     (case_id, f"Case {case_id}", "Imported from the bank portal", dataset,
                      json.dumps(body["attributes"]), account, limit))

    def case_records(self, conn, case_id):
        p = self.person(conn, case_id)
        return {"case_id": case_id, "dataset": p["dataset"], "credit_limit": p["credit_limit"],
                "records": self.records(conn, case_id)}

    # ------------------------------------------------------------ alerts
    def refresh_alerts(self, conn, case_id):
        person = self.person(conn, case_id)
        if person["dataset"] != "credit":
            return
        with db.transaction(conn):
            found = find_alerts(self.engine, self.records(conn, case_id), person["credit_limit"],
                                person["account_id"])
            keys = {(a["record_id"], a["record_version"], a["rule"]) for a in found}
            for old in conn.execute("SELECT * FROM alert WHERE case_id = ?", (case_id,)).fetchall():
                if (old["record_id"], old["record_version"], old["rule"]) not in keys:
                    conn.execute("UPDATE alert SET status = 'resolved' WHERE alert_id = ?", (old["alert_id"],))
            for a in found:
                conn.execute("INSERT INTO alert VALUES (?,?,?,?,?,?,'open',?) "
                             "ON CONFLICT(case_id, record_id, record_version, rule) "
                             "DO UPDATE SET body_json = excluded.body_json",
                             (new_id("al"), case_id, a["record_id"], a["record_version"], a["rule"],
                              json.dumps(a), now()))

    def alert_view(self, row):
        return {**json.loads(row["body_json"]), "alert_id": row["alert_id"], "case_id": row["case_id"],
                "status": row["status"], "created_at": row["created_at"]}

    def dismiss_alert(self, conn, alert_id):
        conn.execute("UPDATE alert SET status = 'dismissed' WHERE alert_id = ? AND status = 'open'", (alert_id,))
        return self.alert_view(self.row(conn, "alert", "alert_id", alert_id, "alert"))

    # ------------------------------------------------------------ reading
    def flags(self, conn, decision_id):
        used = {(r["fact_id"], r["fact_version"]) for r in conn.execute(
            "SELECT fact_id, fact_version FROM fact_use WHERE decision_id = ?", (decision_id,))}
        case_id = self.row(conn, "decision", "decision_id", decision_id, "decision")["case_id"]
        out = []
        for c in conn.execute(f"SELECT * FROM contest WHERE case_id = ? AND status IN {OPEN}", (case_id,)):
            if (c["target_id"], c["target_version"]) in used:
                out.append("under_dispute")
            elif c["type"] == "identity_claim" and c["decision_id"] == decision_id:
                out.append("claim_under_review")
        for a in conn.execute("SELECT * FROM alert WHERE case_id = ? AND status IN ('open','disputed')", (case_id,)):
            if (a["record_id"], a["record_version"]) in used and json.loads(a["body_json"])["alert_class"] == "material":
                out.append("possible_data_error")
        return sorted(set(out))

    def human_on(self, conn, d):
        """The latest human decision that applies to this model decision. An identity release is about the
        application, so it also covers every later Hold on the same application version."""
        held = lambda row: (lambda i: (i["application_id"], i["application_version"]))(json.loads(row["inputs_json"]))
        fraud_hold = d["decision_type"] == "fraud" and json.loads(d["result_json"])["outcome"] == "Hold"
        for h in conn.execute("SELECT * FROM decision WHERE case_id = ? AND decision_type = ? AND kind = 'human' "
                              "ORDER BY seq DESC", (d["case_id"], d["decision_type"])).fetchall():
            if h["parent_id"] == d["decision_id"]:
                return h
            if fraud_hold and json.loads(h["result_json"])["outcome"] == RELEASED and held(d) == held(
                    self.row(conn, "decision", "decision_id", h["parent_id"], "decision")):
                return h
        return None

    def still_held(self, conn, d):
        """A fraud Hold nobody has lifted: the only thing an identity claim can release."""
        human = self.human_on(conn, d)
        return (d["decision_type"] == "fraud" and json.loads(d["result_json"])["outcome"] == "Hold"
                and (human is None or json.loads(human["result_json"])["outcome"] in STILL_HELD))

    def header(self, conn, d):
        result, record = json.loads(d["result_json"]), self.cdr(conn, d["decision_id"])
        human = self.human_on(conn, d) if d["kind"] == "model" else None
        action = human and {"decision_id": human["decision_id"], "verify_code": human["verify_code"],
                            "outcome": json.loads(human["result_json"])["outcome"], "issued_at": human["created_at"]}
        latest = self.current(conn, d["case_id"], d["decision_type"])
        return {"decision_id": d["decision_id"], "case_id": d["case_id"], "decision_type": d["decision_type"],
                "kind": d["kind"], "outcome": result["outcome"],
                "effective_outcome": action["outcome"] if action else result["outcome"], "human_action": action,
                "pending_human": result["requires_human"] and not action, "rule_fired": result["rule_fired"],
                "policy_version": result["policy_version"], "model_sha256": result["model_sha256"],
                "verify_code": d["verify_code"],
                "signature_valid": self.signer.verify(record["body_canonical"].encode(), record["signature"]),
                "issued_at": d["created_at"], "current": d["kind"] == "human" or latest["seq"] == d["seq"],
                "flags": self.flags(conn, d["decision_id"])}

    def used_by(self, conn, fact_id, version, case_id):
        rows = conn.execute("SELECT DISTINCT d.decision_type FROM fact_use f JOIN decision d USING (decision_id) "
                            "WHERE f.fact_id = ? AND f.fact_version = ? AND d.case_id = ?", (fact_id, version, case_id))
        found = {r[0] for r in rows}
        return [t for t in ("credit", "risk", "fraud", "recs") if t in found]

    def your_data(self, conn, case_id, inputs, sources=None):
        if "records" in inputs:
            hits = scan(inputs["records"])
            return {"credit_limit": inputs["limit"], "fields": [], "records": [
                {**r, "used_by": self.used_by(conn, r["record_id"], r["version"], case_id),
                 "flags": [h["rule"] for h in hits if h["record_id"] == r["record_id"]]}
                for r in inputs["records"] if sources is None or r["record_id"] in sources]}
        group_of = {f: g for g, fs in FRAUD_GROUPS.items() for f in fs}
        fields = []
        for name, label in FIELD_LABELS.items():
            fact = f"{inputs['application_id']}.{name}"
            if sources is not None and fact not in sources:
                continue
            value = self.engine_value(inputs, name)
            fields.append({"field": name, "label": label, "group": group_of[name], "value": value,
                           "captured": value is not None,
                           "used_by": self.used_by(conn, fact, inputs["application_version"], case_id)})
        return {"credit_limit": None, "records": [], "fields": fields}

    def engine_value(self, inputs, name):
        from core.features import features_fraud
        return features_fraud(inputs["application"])[name][0]

    def lineage(self, conn, decision_id, term):
        d = self.row(conn, "decision", "decision_id", decision_id, "decision")
        for item in json.loads(d["result_json"])["inputs"]:
            if item["name"] == term:
                data = self.your_data(conn, d["case_id"], json.loads(d["inputs_json"]), set(item["source_ids"]))
                if term == "pay_to_bill_5m" and item["value"] is None:
                    data["note"] = text("No prior bill: there is no earlier bill to compare your payments with.")
                return data
        raise ApiError(404, "term not found")

    def bias(self, person, decision_type):
        attributes, unknown = json.loads(person["attributes_json"]), "not stated"
        age = attributes.get("age")
        if decision_type == "credit":
            validation = self.engine.manifest["credit"]["validation"]
            bracket = (unknown if age is None else
                       "<30" if age < 30 else "30-39" if age < 40 else "40-49" if age < 50 else "50+")
            tables = [("sex", attributes.get("sex", unknown), validation["false_decline_by_sex"]),
                      ("age", bracket, validation["false_decline_by_age"])]
            measure, label = "False-decline rate among people who did not default", validation["label"]
        elif decision_type == "fraud":
            validation = self.engine.manifest["fraud"]["validation"]
            bracket = unknown if age is None else "over 50" if age > 50 else "50 and under"
            tables = [("age", bracket, validation["false_hold_by_age"])]
            measure, label = "False-hold rate among genuine applicants", validation["label"]
        else:
            return []
        out = []
        for attribute, mine, table in tables:
            rows = [{"group": g, "n": v["n"], "sufficient": v["n"] >= 30,
                     "rate": v["false_flag_rate"] if v["n"] >= 30 else None,
                     "ci95": wilson(v["false_flag_rate"] * v["n"], v["n"]) if v["n"] >= 30 else None}
                    for g, v in table.items()]
            if mine not in table:  # a group the data does not record, so nothing was measured for it
                rows.append({"group": mine, "n": 0, "sufficient": False, "rate": None, "ci95": None})
            out.append({"attribute": attribute, "your_group": mine, "measure": measure, "data_label": label,
                        "rows": rows, "note": "A disparity to investigate, not proof."})
        return out

    def model_card(self, decision_type):
        kind = "fraud" if decision_type == "fraud" else "credit"
        v = self.engine.manifest[kind]["validation"]
        metrics = {k: v[k] for k in ("roc_auc", "pr_auc", "brier")}
        if kind == "fraud":
            metrics["recall_at_5fpr"] = v["recall_at_5fpr"]
            return {"model": "Explainable Boosting Machine (glass box)", "data": "Bank Account Fraud (NeurIPS 2022), synthetic",
                    "licence": "CC BY-NC-SA 4.0", "metrics": metrics,
                    "limits": ["Synthetic data", "Figures are from month 4, not the sealed test",
                               "Applicants over 50 are held more often than younger ones"]}
        return {"model": "Explainable Boosting Machine (glass box)", "data": "UCI Default of Credit Card Clients, Taiwan 2005",
                "licence": "CC BY 4.0", "metrics": metrics,
                "limits": ["Old, non-Indian data", "Figures are from validation, not the sealed test",
                           "Risk and suggestions use assumed constants"]}

    def checks(self, conn, decision_id):
        d = self.row(conn, "decision", "decision_id", decision_id, "decision")
        result, inputs = json.loads(d["result_json"]), json.loads(d["inputs_json"])
        hits = scan(inputs["records"]) if "records" in inputs else []
        second = result["second_opinion"]
        messages = {"S1": "Payment appears to cover the bill. Please check this month.",
                    "S2": "Unusual balance; please check."}
        return {"bias": self.bias(self.person(conn, d["case_id"]), d["decision_type"]),
                "candidates": [{"rule": h["rule"], "record_id": h["record_id"], "message": text(messages[h["rule"]])}
                               for h in hits],
                "model_card": self.model_card(d["decision_type"]),
                "second_opinion": {**second, "probability": None} if second else None}

    def why(self, conn, d, result, inputs):
        kind = d["decision_type"]
        why = {"policy_line": text(policy_line(result)), "reasons": [], "start_points": None, "bars": [],
               "total_points": None, "thresholds": [], "risk": result["risk"], "actions": [],
               "disclaimer": text(DISCLAIMER)}
        if result["terms"]:
            policy = self.engine.policy[kind]
            why["reasons"] = reason_rows(result, inputs.get("records"))
            why["start_points"] = result["start_points"]
            why["bars"] = [{"group": g, "points": p} for g, p in group_points(result["terms"]).items()]
            why["total_points"] = result["start_points"] + sum(t["points"] for t in result["terms"])
            cuts = ([("Review", policy["review_pd"]), ("Decline", policy["decline_pd"])] if kind == "credit"
                    else [("Verify", policy["verify_p"]), ("Hold", policy["hold_p"])])
            why["thresholds"] = [{"label": n, "points": math.log(p / (1 - p)) * POINTS} for n, p in cuts]
        if result["recs"]:
            hidden = {r[0] for r in conn.execute(
                "SELECT action_id FROM recommendation_feedback WHERE decision_id = ?", (d["decision_id"],))}
            why["actions"] = [a for a in result["recs"]["actions"] if a["id"] not in hidden][:3]
        return why

    def statement(self, conn, decision_id):
        d = self.row(conn, "decision", "decision_id", decision_id, "decision")
        if d["kind"] != "model":
            raise ApiError(400, "statements are built for model decisions; verify shows human actions")
        result, inputs = json.loads(d["result_json"]), json.loads(d["inputs_json"])
        paths = []
        if d["decision_type"] in ("credit", "risk"):
            paths.append({"type": "record_dispute", "label": text("This record is wrong"),
                          "target_ids": [r["record_id"] for r in inputs["records"]],
                          "fields": ["status", "bill", "paid"]})
        if d["decision_type"] == "risk" and not self.tier_reviewed(conn, decision_id):
            paths.append({"type": "tier_review", "label": text("Ask a person to review my tier"),
                          "target_ids": [decision_id], "fields": []})
        if self.still_held(conn, d):
            paths.append({"type": "identity_claim", "label": text("This was me"), "target_ids": [decision_id],
                          "fields": []})
        contests = conn.execute("SELECT * FROM contest WHERE case_id = ? ORDER BY created_at", (d["case_id"],))
        return {"header": self.header(conn, d), "why": self.why(conn, d, result, inputs),
                "your_data": self.your_data(conn, d["case_id"], inputs), "checks": self.checks(conn, decision_id),
                "contest": {"paths": paths, "contests": [self.summary(c) for c in contests]}}

    def inbox(self, conn, case_id):
        person = self.person(conn, case_id)
        alerts = [self.alert_view(a) for a in conn.execute(
            "SELECT * FROM alert WHERE case_id = ? AND status IN ('open','disputed')", (case_id,))]
        order = {"material": 0, "minor": 1, "no_estimate": 2}
        latest = [self.current(conn, case_id, t) for t in ("credit", "risk", "fraud", "recs")]
        return {"case": self.case_summary(person), "alerts": sorted(alerts, key=lambda a: order[a["alert_class"]]),
                "decisions": [self.header(conn, d) for d in latest if d]}

    def case_summary(self, p):
        return {"case_id": p["case_id"], "display_name": p["display_name"], "persona_label": p["persona_label"],
                "dataset": p["dataset"]}

    # ------------------------------------------------------------ contests
    def summary(self, c):
        return {"contest_id": c["contest_id"], "type": c["type"], "status": c["status"], "version": c["version"],
                "day": day_count(c["created_at"])}

    def contest(self, conn, contest_id):
        return self.row(conn, "contest", "contest_id", contest_id, "contest")

    def contest_view(self, c):
        return {**self.summary(c), "case_id": c["case_id"], "decision_id": c["decision_id"],
                "target_id": c["target_id"], "target_version": c["target_version"],
                "claim": json.loads(c["claim_json"]), "evidence_refs": json.loads(c["evidence_json"]),
                "rationale": c["rationale"], "from_alert_id": c["from_alert_id"]}

    def tier_reviewed(self, conn, decision_id):
        return conn.execute("SELECT 1 FROM contest WHERE decision_id = ? AND type = 'tier_review' AND "
                            "status = 'Reviewed'", (decision_id,)).fetchone()

    def open_contests(self, conn, case_id, kind):
        return conn.execute(f"SELECT * FROM contest WHERE case_id = ? AND type = ? AND status IN {OPEN}",
                            (case_id, kind)).fetchall()

    def move(self, conn, contest_id, status, **columns):
        sets = "".join(f", {k} = ?" for k in columns)
        conn.execute(f"UPDATE contest SET status = ?, version = version + 1{sets} WHERE contest_id = ?",
                     (status, *columns.values(), contest_id))

    def create_contest(self, conn, case_id, actor, body, key):
        # Canonical JSON cannot represent an overflowed number. Reject it before
        # hashing the request or opening a transaction.
        value = (body["claim"] or {}).get("value")
        if isinstance(value, (int, float)) and not -float_info.max <= value <= float_info.max:
            raise ApiError(400, "claimed value is out of range")
        request_hash = digest(body)
        with db.transaction(conn):
            seen = conn.execute("SELECT * FROM contest WHERE idempotency_key = ?", (f"{case_id}:{key}",)).fetchone()
            if seen:
                if seen["request_hash"] != request_hash:
                    raise ApiError(409, "Idempotency-Key was used for a different request")
                return self.contest_view(seen)
            d = self.row(conn, "decision", "decision_id", body["decision_id"], "decision")
            if d["case_id"] != case_id:
                raise ApiError(404, "decision not found")
            kind, claim = body["type"], body["claim"]
            allowed = self.engine.adapters[d["decision_type"]]["contest_paths"]
            if kind not in allowed or d["kind"] != "model":
                raise ApiError(400, "this contest type does not apply to this decision")
            if d["seq"] != self.current(conn, case_id, d["decision_type"])["seq"]:
                raise ApiError(409, "decision is no longer current, refresh")
            if kind == "record_dispute":
                record = conn.execute("SELECT * FROM credit_record WHERE record_id = ? AND case_id = ? AND "
                                      "is_current = 1", (body["target_id"], case_id)).fetchone()
                if not record:
                    raise ApiError(404, "record not found")
                if record["version"] != body["target_version"]:
                    raise ApiError(409, "record changed, refresh")
                if not claim or claim["field"] == "identity" or isinstance(claim["value"], str):
                    raise ApiError(400, "a record dispute needs a status, bill or paid claim")
                value = claim["value"]
                if (claim["field"] == "status" and (value != int(value) or not -2 <= value <= 8)) or (
                        claim["field"] == "paid" and value < 0):
                    raise ApiError(400, "claimed value is out of range")
                claim = {**claim, "value": int(value) if claim["field"] == "status" else float(value)}
            else:
                if body["target_id"] != body["decision_id"]:
                    raise ApiError(400, "target_id must be the decision id")
                if kind == "identity_claim" and json.loads(d["result_json"])["outcome"] != "Hold":
                    raise ApiError(400, "only a Hold can be claimed")
                if kind == "identity_claim" and not self.still_held(conn, d):
                    raise ApiError(409, "this application is no longer on hold")
                if kind == "tier_review" and self.tier_reviewed(conn, d["decision_id"]):
                    raise ApiError(409, "a person has already reviewed this tier")
            # a claim or tier review is about the case, so rescoring does not make room for a second one
            if any(kind != "record_dispute" or c["target_id"] == body["target_id"]
                   for c in self.open_contests(conn, case_id, kind)):
                raise ApiError(409, "a contest is already open for this target")
            if body["from_alert_id"]:
                alert = self.row(conn, "alert", "alert_id", body["from_alert_id"], "alert")
                if alert["case_id"] != case_id or alert["record_id"] != body["target_id"]:
                    raise ApiError(400, "alert does not match the target")
                conn.execute("UPDATE alert SET status = 'disputed' WHERE alert_id = ?", (alert["alert_id"],))
            contest_id = new_id("ct")
            conn.execute("INSERT INTO contest VALUES (?,?,?,?,?,?,?,'Submitted',1,?,?,?,?,NULL,NULL,NULL,'[]',?)",
                         (contest_id, case_id, body["decision_id"], kind, body["target_id"], body["target_version"],
                          json.dumps(claim), f"{case_id}:{key}", request_hash, body["from_alert_id"],
                          json.dumps(body["evidence_refs"]), now()))
            self.event(conn, contest_id, "submitted", actor)
            self.update_packet(conn, contest_id)
        return self.contest_view(self.contest(conn, contest_id))

    def add_evidence(self, conn, contest_id, actor, reference):
        with db.transaction(conn):
            c = self.contest(conn, contest_id)
            if c["status"] not in ("Submitted", "UnderReview", "NeedsEvidence"):
                raise ApiError(409, "contest is closed to new evidence")
            refs = json.loads(c["evidence_json"])
            if reference not in refs:
                status = "UnderReview" if c["status"] == "NeedsEvidence" else c["status"]
                self.move(conn, contest_id, status, evidence_json=json.dumps(refs + [reference]))
                self.event(conn, contest_id, "evidence_added", actor, reference=reference)
                self.update_packet(conn, contest_id)
        return self.contest_view(self.contest(conn, contest_id))

    def queue(self, conn):
        rows = conn.execute(f"SELECT * FROM contest WHERE status IN {OPEN} AND type != 'tier_review' "
                            "ORDER BY created_at")
        return [self.summary(c) for c in rows]

    def verification(self, conn, contest_id, actor):
        if self.contest(conn, contest_id)["type"] == "tier_review":
            raise ApiError(400, "a tier review goes to an officer")
        with db.transaction(conn):
            if self.contest(conn, contest_id)["status"] == "Submitted":
                self.move(conn, contest_id, "UnderReview")
                self.event(conn, contest_id, "opened", actor)
                self.update_packet(conn, contest_id)
        c = self.contest(conn, contest_id)
        claim = json.loads(c["claim_json"])
        field = claimed = recorded = None
        facts = {}
        if c["type"] == "record_dispute":
            r = conn.execute("SELECT * FROM credit_record WHERE record_id = ? AND version = ?",
                             (c["target_id"], c["target_version"])).fetchone()
            field, claimed, recorded = claim["field"], claim["value"], r[claim["field"]]
            facts = {"month": r["month"], "status": r["status"], "bill": r["bill"], "paid": r["paid"]}
            previous = conn.execute("SELECT * FROM credit_record WHERE case_id = ? AND month < ? AND is_current = 1 "
                                    "ORDER BY month DESC LIMIT 1", (c["case_id"], r["month"])).fetchone()
            if previous:
                facts["previous_month_bill"] = previous["bill"]
        elif c["type"] == "identity_claim":
            fields = self.inputs_for(conn, self.person(conn, c["case_id"]))["application"]
            facts = {k: fields[k] for k in ("phone_home_valid", "phone_mobile_valid", "email_is_free")}
        return {**self.summary(c), "target_id": c["target_id"], "field": field, "recorded_value": recorded,
                "claimed_value": claimed, "evidence_refs": json.loads(c["evidence_json"]), "facts": facts}

    def require_version(self, c, if_match):
        if c["version"] != if_match:
            raise ApiError(409, "contest changed, refresh")

    def verdict(self, conn, contest_id, actor, body, if_match):
        with db.transaction(conn):
            c = self.contest(conn, contest_id)
            self.require_version(c, if_match)
            if c["status"] not in ("Submitted", "UnderReview") or c["type"] == "tier_review":
                raise ApiError(409, f"no verdict possible while {c['status']}")
            verdict = body["verdict"]
            if verdict == "accept" and not (body["confirmation_ref"] and json.loads(c["evidence_json"])):
                raise ApiError(409, "accepting needs an evidence reference and a confirmation reference")
            status = {"accept": "Accepted", "reject": "Rejected", "request_evidence": "NeedsEvidence"}[verdict]
            self.move(conn, contest_id, status, rationale=body["rationale"], reviewer=actor,
                      confirmation_ref=body["confirmation_ref"])
            conn.execute("INSERT INTO review(contest_id, reviewer, verdict, confirmation_ref, rationale, at) "
                         "VALUES (?,?,?,?,?,?)", (contest_id, actor, verdict, body["confirmation_ref"],
                                                  body["rationale"], now()))
            if status == "Rejected" and c["from_alert_id"]:
                conn.execute("UPDATE alert SET status = 'resolved' WHERE alert_id = ?", (c["from_alert_id"],))
            self.event(conn, contest_id, f"verdict_{verdict}", actor, rationale=body["rationale"])
            self.update_packet(conn, contest_id)
        return self.contest_view(self.contest(conn, contest_id))

    def preview(self, conn, contest_id):
        """Recompute with the claimed value. Writes nothing."""
        c = self.contest(conn, contest_id)
        if c["type"] != "record_dispute":
            raise ApiError(400, "only record disputes have a preview")
        inputs = self.inputs_for(conn, self.person(conn, c["case_id"]))
        claim = json.loads(c["claim_json"])
        record = next((r for r in inputs["records"] if r["record_id"] == c["target_id"]), None)
        if record["version"] != c["target_version"]:
            raise ApiError(409, "record changed, refresh")
        changed = with_change(inputs["records"], c["target_id"], {claim["field"]: claim["value"]})
        return proof(self.run(inputs), self.run({**inputs, "records": changed}), [record["month"]])

    def impact(self, conn, contest_id):
        c = self.contest(conn, contest_id)
        if c["status"] != "Accepted":
            raise ApiError(403, "impact is shown only after an accepting verdict and before commit")
        base = {"contest_id": contest_id, "type": c["type"], "proof": None, "release": None}
        if c["type"] == "record_dispute":
            return {**base, "proof": self.preview(conn, contest_id)}
        return {**base, "release": {"from": "Hold", "to": RELEASED}}

    def commit(self, conn, contest_id, actor, if_match):
        with db.transaction(conn):
            c = self.contest(conn, contest_id)
            self.require_version(c, if_match)
            if c["status"] != "Accepted":
                raise ApiError(409, f"cannot commit while {c['status']}")
            if c["type"] == "record_dispute":
                ids, status = self.commit_record(conn, c), "Redecided"
            else:
                ids, status = [self.commit_release(conn, c)], "Released"
            self.move(conn, contest_id, status, new_decisions_json=json.dumps(ids))
            self.event(conn, contest_id, status.lower(), actor, new_decision_ids=ids)
            self.update_packet(conn, contest_id)
        self.refresh_alerts(conn, c["case_id"])
        version = self.contest(conn, contest_id)["version"]
        return {"contest_id": contest_id, "status": status, "version": version, "new_decision_ids": ids}

    def commit_record(self, conn, c):
        old = conn.execute("SELECT * FROM credit_record WHERE record_id = ? AND is_current = 1",
                           (c["target_id"],)).fetchone()
        if old["version"] != c["target_version"]:
            raise ApiError(409, "record changed, refresh")
        claim = json.loads(c["claim_json"])
        values = {"status": old["status"], "bill": old["bill"], "paid": old["paid"], claim["field"]: claim["value"]}
        affected = [d for d in (self.current(conn, c["case_id"], t) for t in CREDIT_TYPES) if d and conn.execute(
            "SELECT 1 FROM fact_use WHERE decision_id = ? AND fact_id = ? AND fact_version = ?",
            (d["decision_id"], c["target_id"], old["version"])).fetchone()]
        conn.execute("UPDATE credit_record SET is_current = 0 WHERE record_id = ? AND version = ?",
                     (c["target_id"], old["version"]))
        conn.execute("INSERT INTO credit_record VALUES (?,?,?,?,?,?,?,1,?)",
                     (c["target_id"], old["version"] + 1, c["case_id"], old["month"], values["status"],
                      values["bill"], values["paid"], now()))
        inputs = self.inputs_for(conn, self.person(conn, c["case_id"]))
        results, bundle, ids = self.run(inputs), new_id("b"), []
        for d in affected:
            result, before = results[d["decision_type"]], json.loads(d["result_json"])
            if result["dependencies"] != before.get("dependencies"):
                raise ApiError(409, "model or policy changed since the original decision")
            ids.append(self.record_decision(conn, c["case_id"], result, inputs, bundle, d["decision_id"]))
            if self.fault:
                self.fault()
        self.write_receipt(conn, c, old, values, affected, ids)
        return ids

    def write_receipt(self, conn, c, old_record, values, affected, new_ids):
        """The signed Correction Impact Proof (plan §10.7). Call inside the commit transaction."""
        claim = json.loads(c["claim_json"])
        before = {d["decision_type"]: json.loads(d["result_json"]) for d in affected}
        rows = [self.row(conn, "decision", "decision_id", i, "decision") for i in new_ids]
        after = {d["decision_type"]: json.loads(d["result_json"]) for d in rows}
        complete = set(CREDIT_TYPES) <= set(before) and set(CREDIT_TYPES) <= set(after)
        link = lambda i: {"decision_id": i, "cdr_signature": self.cdr(conn, i)["signature"]}
        prediction = None
        if c["from_alert_id"] and complete:
            alert = json.loads(self.row(conn, "alert", "alert_id", c["from_alert_id"], "alert")["body_json"])
            actual = effects(before, after)
            key = lambda items: [(e["decision_type"], e["new_outcome"], e.get("new_actions")) for e in items]
            prediction = {"predicted": alert["effects"], "actual": actual,
                          "match": key(alert["effects"]) == key(actual)}
        body = {"contest_id": c["contest_id"], "record_id": c["target_id"], "month": old_record["month"],
                "field": claim["field"], "old_value": old_record[claim["field"]], "new_value": values[claim["field"]],
                "old_version": old_record["version"], "new_version": old_record["version"] + 1,
                "reviewer": c["reviewer"], "confirmation_ref": c["confirmation_ref"],
                "old_decisions": [link(d["decision_id"]) for d in affected],
                "new_decisions": [link(i) for i in new_ids],
                "proof": proof(before, after, [old_record["month"]]) if complete else None,
                "alert_prediction": prediction, "issued_at": now()}
        signed = canonical(body)
        conn.execute("INSERT INTO receipt VALUES (?,?,?,?,?)",
                     (c["contest_id"], json.dumps(body), signed.decode(), self.signer.sign(signed),
                      self.signer.fingerprint))

    def receipt(self, conn, contest_id):
        r = conn.execute("SELECT * FROM receipt WHERE contest_id = ?", (contest_id,)).fetchone()
        return r and {"body": json.loads(r["body_json"]), "body_canonical": r["body_canonical"],
                      "signature": r["signature"], "issuer_key_fp": r["issuer_key_fp"]}

    def receipt_between(self, conn, case_id, old_id, new_id):
        """The signed proof of the one correction that turned the old decision into the new one, if there was one."""
        for c in conn.execute("SELECT contest_id FROM contest WHERE case_id = ? AND status = 'Redecided'",
                              (case_id,)).fetchall():
            receipt = self.receipt(conn, c["contest_id"])
            if receipt and all(i in [d["decision_id"] for d in receipt["body"][k]]
                               for i, k in ((old_id, "old_decisions"), (new_id, "new_decisions"))):
                return receipt
        return None

    def human_decision(self, conn, parent, outcome, record):
        """A person's action as its own signed decision, linked to the model decision it acted on."""
        before = json.loads(parent["result_json"])
        result = {**before, "kind": "human", "outcome": outcome, "rule_fired": "human", "inputs": [], "terms": [],
                  "start_points": None, "intercept_logit": None, "total_logit": None, "probability": None,
                  "reason_ids": [], "requires_human": False, "human_review_reasons": [], "second_opinion": None,
                  "risk": None, "recs": None}
        return self.record_decision(conn, parent["case_id"], result, record, new_id("b"), parent["decision_id"])

    def commit_release(self, conn, c):
        hold = self.row(conn, "decision", "decision_id", c["decision_id"], "decision")
        if not self.still_held(conn, hold):
            raise ApiError(409, "this application is no longer on hold")
        return self.human_decision(conn, hold, RELEASED, {
            "contest_id": c["contest_id"], "reviewer": c["reviewer"], "rationale": c["rationale"],
            "confirmation_ref": c["confirmation_ref"], "at": now()})

    # ------------------------------------------------------------ officer and recommendations
    def officer_action(self, conn, decision_id, actor, body):
        with db.transaction(conn):
            d = self.row(conn, "decision", "decision_id", decision_id, "decision")
            if d["kind"] != "model" or d["seq"] != self.current(conn, d["case_id"], d["decision_type"])["seq"]:
                raise ApiError(409, "act on the current model decision")
            action, was, kind = body["action"], json.loads(d["result_json"])["outcome"], d["decision_type"]
            if action == "tier_review" and kind != "risk":
                raise ApiError(400, "only a risk tier has a tier review")
            if kind == "fraud" and self.open_contests(conn, d["case_id"], "identity_claim"):
                raise ApiError(409, "an identity claim is open: a reviewer decides it first")
            # a request for a tier review reopens a tier that was already confirmed; any action answers it
            asked = self.open_contests(conn, d["case_id"], "tier_review") if kind == "risk" else []
            if self.human_on(conn, d) and not asked:
                raise ApiError(409, "a person has already acted on this decision")
            if action == "override" and (
                    body["outcome"] == was or body["outcome"] not in OVERRIDE_OUTCOMES.get(kind, ())):
                raise ApiError(400, "choose a different outcome valid for this decision type")
            outcome = {"confirm": f"Confirmed: {was}", "override": f"Overridden to {body['outcome']}",
                       "tier_review": f"Tier reviewed: {was}"}[action]
            conn.execute("INSERT INTO officer_action(decision_id, actor, action, reason, outcome, at) "
                         "VALUES (?,?,?,?,?,?)", (decision_id, actor, action, body["reason"], outcome, now()))
            new = self.human_decision(conn, d, outcome, {"officer": actor, "action": action,
                                                         "rationale": body["reason"], "at": now()})
            for c in asked:
                self.move(conn, c["contest_id"], "Reviewed", reviewer=actor, rationale=body["reason"],
                          new_decisions_json=json.dumps([new]))
                self.event(conn, c["contest_id"], "reviewed", actor, outcome=outcome, new_decision_ids=[new])
                self.update_packet(conn, c["contest_id"])
        return self.header(conn, self.row(conn, "decision", "decision_id", new, "decision"))

    def officer_queue(self, conn):
        requests = {r[0] for r in conn.execute(
            f"SELECT case_id FROM contest WHERE type = 'tier_review' AND status IN {OPEN}")}
        out = []
        for p in conn.execute("SELECT case_id FROM person").fetchall():
            for kind in ("credit", "risk", "fraud"):
                d = self.current(conn, p["case_id"], kind)
                if not d:
                    continue
                result, header = json.loads(d["result_json"]), self.header(conn, d)
                reasons = result["human_review_reasons"] if header["pending_human"] else []
                if kind == "risk" and p["case_id"] in requests:
                    reasons = reasons + ["tier_review_requested"]
                if reasons:
                    out.append({"decision_id": d["decision_id"], "case_id": p["case_id"], "decision_type": kind,
                                "outcome": result["outcome"], "flags": header["flags"],
                                "reasons": reasons})
        return out

    def feedback(self, conn, item, case_id, reason_code):
        decision_id, _, action_id = item.partition(":")
        d = self.row(conn, "decision", "decision_id", decision_id, "decision")
        if d["case_id"] != case_id:
            raise ApiError(404, "decision not found")
        recs = json.loads(d["result_json"])["recs"]
        if not recs or action_id not in [a["id"] for a in recs["actions"]]:
            raise ApiError(404, "recommendation not found")
        conn.execute("INSERT OR IGNORE INTO recommendation_feedback VALUES (?,?,?,?)",
                     (decision_id, action_id, reason_code, now()))
        return self.why(conn, d, json.loads(d["result_json"]), json.loads(d["inputs_json"]))["actions"]

    # ------------------------------------------------------------ verify, compare, packet
    def replay(self, d):
        """Runs the stored inputs again. Everything the decision depended on must be loaded, and everything it
        produced must come out the same."""
        stored, inputs = json.loads(d["result_json"]), json.loads(d["inputs_json"])
        was, loaded = stored.get("dependencies") or {}, self.engine.dependencies(d["decision_type"])
        if was != loaded:
            names = sorted(k for k in {*was, *loaded} if was.get(k) != loaded.get(k))
            return {"ok": None, "detail": f"Replay unavailable: another version is loaded ({', '.join(names)})."}
        fresh = json.loads(json.dumps(self.run(inputs)[d["decision_type"]]))
        different = sorted(k for k in {*stored, *fresh} if k not in stored or k not in fresh
                           or not same(stored[k], fresh[k]))
        line = f"replay differs: {', '.join(different)}" if different else "replayed, match"
        return {"ok": not different, "detail": f"Model result: {stored['outcome']} ({line})."}

    def chain(self, conn, case_id):
        """Every decision of the case has its record, in order, linked and signed."""
        decisions = [r[0] for r in conn.execute("SELECT decision_id FROM decision WHERE case_id = ? ORDER BY seq",
                                                (case_id,))]
        rows = conn.execute("SELECT * FROM cdr WHERE case_id = ? ORDER BY seq", (case_id,)).fetchall()
        previous = None
        for n, (decision_id, r) in enumerate(zip_longest(decisions, rows), 1):
            intact = (r is not None and decision_id == r["decision_id"]
                      and json.loads(r["body_canonical"])["decision_id"] == decision_id
                      and r["prev_hash"] == previous == json.loads(r["body_canonical"])["prev_hash"]
                      and self.signer.verify(r["body_canonical"].encode(), r["signature"]))
            if not intact:
                return {"ok": False, "detail": f"Chain broken at record {n}."}
            previous = digest(json.loads(r["body_canonical"]))
        return {"ok": True, "detail": f"{len(rows)} records for this case, every link matches."}

    def verify(self, conn, code):
        d = self.row(conn, "decision", "verify_code", code.upper(), "verify code")
        record = self.cdr(conn, d["decision_id"])
        body = record["body"]
        known = self.signer.fingerprint == record["issuer_key_fp"] == body.get("issuer_key_fp")
        signed = known and self.signer.verify(record["body_canonical"].encode(), record["signature"])
        intact = (body.get("inputs_digest") == digest(json.loads(d["inputs_json"]))
                  and body.get("result_digest") == digest(json.loads(d["result_json"])))
        out = {"decision_id": d["decision_id"], "decision_type": d["decision_type"], "kind": d["kind"],
               "outcome": json.loads(d["result_json"])["outcome"], "chain": self.chain(conn, d["case_id"]),
               "cdr": record, "human_record": None}
        failure = "Unknown issuer." if not known else "Signature invalid or stored data altered."
        if d["kind"] == "human":
            out["signature"] = {"ok": signed, "detail": "Signature valid." if signed else failure}
            out["human_record"] = {"ok": signed and intact, "detail": "Human action: record intact."
                                   if signed and intact else "Human action: stored record was altered."}
            out["replay"] = self.replay(self.row(conn, "decision", "decision_id", d["parent_id"], "decision"))
        else:
            ok = signed and intact
            out["signature"] = {"ok": ok, "detail": f"Signature valid for issuer key {self.signer.fingerprint}."
                                if ok else failure}
            out["replay"] = self.replay(d)
        return out

    def credit_state(self, conn, d):
        """The credit, risk and suggestion decisions standing once d was written. A rescore may have stored only
        some of them, so the others come from earlier bundles."""
        last = conn.execute("SELECT MAX(seq) FROM decision WHERE bundle_id = ?", (d["bundle_id"],)).fetchone()[0]
        return [conn.execute("SELECT * FROM decision WHERE case_id = ? AND decision_type = ? AND kind = 'model' AND "
                             "seq <= ? ORDER BY seq DESC LIMIT 1", (d["case_id"], t, last)).fetchone()
                for t in CREDIT_TYPES]

    def credit_bundle(self, rows):
        """(results by type, records) of one version's three decisions, if they share their records."""
        if [r and r["decision_type"] for r in rows] != CREDIT_TYPES:
            raise ApiError(409, "comparison needs the credit, risk and suggestion decisions of both versions")
        results = {r["decision_type"]: json.loads(r["result_json"]) for r in rows}
        inputs = [json.loads(r["inputs_json"]) for r in rows]
        if any(i != inputs[0] for i in inputs) or not results["risk"]["risk"]:
            raise ApiError(409, "these decisions do not share one complete set of records")
        return results, inputs[0]["records"]

    def require_one_version(self, results):
        """Only the facts may differ in a comparison, so every model, calibration and policy must be the same."""
        used = {}
        for result in results:
            if not result.get("dependencies"):
                raise ApiError(409, "comparison unavailable: the versions behind one decision were not recorded")
            for name, value in result["dependencies"].items():
                if used.setdefault(name, value) != value:
                    raise ApiError(409, f"these decisions were made with different versions ({name})")

    def compare(self, conn, old_id, new_id_):
        old = self.row(conn, "decision", "decision_id", old_id, "decision")
        new = self.row(conn, "decision", "decision_id", new_id_, "decision")
        if old["case_id"] != new["case_id"]:
            raise ApiError(400, "decisions belong to different cases")
        if old["kind"] != "model" or new["kind"] != "model":
            raise ApiError(400, "comparison is between two model decisions")
        if old["seq"] > new["seq"]:
            raise ApiError(409, "the first decision must be the earlier one")
        receipt = self.receipt_between(conn, old["case_id"], old_id, new_id_)
        if receipt:  # the decisions the proof was signed over
            pick = lambda key: sorted((self.row(conn, "decision", "decision_id", d["decision_id"], "decision")
                                       for d in receipt["body"][key]),
                                      key=lambda r: CREDIT_TYPES.index(r["decision_type"]))
            olds, news = pick("old_decisions"), pick("new_decisions")
        else:
            olds, news = self.credit_state(conn, old), self.credit_state(conn, new)
        (before, records0), (after, records1) = self.credit_bundle(olds), self.credit_bundle(news)
        self.require_one_version([*before.values(), *after.values()])
        changed = [r["month"] for r, s in zip(records1, records0) if r != s]
        if not changed:
            raise ApiError(409, "no record differs between these decisions")
        return {"old_decision_id": old_id, "new_decision_id": new_id_, "proof": proof(before, after, changed),
                "receipt": receipt}

    def update_packet(self, conn, contest_id):
        c = self.contest(conn, contest_id)
        ids = [c["decision_id"], *json.loads(c["new_decisions_json"])]
        events = [{"type": e["type"], "at": e["at"], "actor": e["actor"], "detail": json.loads(e["detail_json"]),
                   "signature": e["signature"]} for e in
                  conn.execute("SELECT * FROM audit_event WHERE contest_id = ? ORDER BY id", (contest_id,))]
        view = self.contest_view(c)
        original = alert = None
        if c["type"] == "record_dispute":
            record = conn.execute("SELECT * FROM credit_record WHERE record_id = ? AND version = ?",
                                  (c["target_id"], c["target_version"])).fetchone()
            original = record[json.loads(c["claim_json"])["field"]]
        if c["from_alert_id"]:  # the person's copy only; reviewers cannot read packets
            alert = self.alert_view(self.row(conn, "alert", "alert_id", c["from_alert_id"], "alert"))
        body = {"contest": view, "submitted_at": c["created_at"], "original_value": original, "alert": alert,
                "receipt": self.receipt(conn, contest_id), "cdrs": [self.cdr(conn, i) for i in ids],
                "events": events,
                "clock": {"days_since_submission": view["day"], "resolution_limit_days": 30,
                          "note": "How this would apply to an Indian lender: 30 calendar days for credit "
                                  "information disputes, then Rs 100 per day (RBI, October 2023)."},
                "letter": text(f"I contest a decision on my account. Please check {c['target_id']} "
                               f"(contest {contest_id}) and tell me the result in writing."),
                "issuer_key_fp": self.signer.fingerprint}
        signed = canonical(body)
        revision = conn.execute("SELECT COUNT(*) FROM packet WHERE contest_id = ?", (contest_id,)).fetchone()[0] + 1
        conn.execute("INSERT INTO packet VALUES (?,?,?,?,?)",
                     (contest_id, revision, json.dumps(body), self.signer.sign(signed), now()))

    def packet(self, conn, contest_id):
        r = conn.execute("SELECT * FROM packet WHERE contest_id = ? ORDER BY revision DESC LIMIT 1",
                         (contest_id,)).fetchone()
        if not r:
            raise ApiError(404, "packet not found")
        body = json.loads(r["body_canonical"])
        return {**body, "packet_canonical": canonical(body).decode(), "packet_signature": r["signature"]}

    def health(self):
        return {"decision_core_version": CORE_VERSION, "models": self.engine.model_sha,
                "policies": self.engine.policy_sha}
