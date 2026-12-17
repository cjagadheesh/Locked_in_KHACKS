"""The one decision core (plan §5): credit EBM + XGBoost check, risk, recommendations, fraud EBM.

Pure: inputs in, results out. No database, no signing, no network.
"""
import hashlib, json, math
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
import xgboost as xgb

from core import adapters
from core.adapters import IntegrityError, check_features  # noqa: F401
from core.features import (CREDIT_FEATURES, FRAUD_CATEGORICAL, FRAUD_INPUTS, _MINUS_ONE_IS_MISSING,
                           features_credit, features_fraud)
from core.multiplicity import CREDIT_GROUPS, compare_models, credit_band
from core.reasons import FRAUD_GROUPS, top_reason_ids
from core.recs import recommend

CORE_VERSION = "1.1.0"
SCHEMA_VERSION = "1.2.0"
POINTS = 20 / math.log(2)
ROOT = Path(__file__).resolve().parents[1]
ESSENTIAL_FRAUD = [f for f in FRAUD_INPUTS if f not in _MINUS_ONE_IS_MISSING | {"intended_balcon_amount"}]


def sigmoid(z):
    return 1 / (1 + math.exp(-z))


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _sha_obj(obj):
    """As training/common.py computes it for the manifests' policy_sha256."""
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class Engine:
    def __init__(self, artifacts=ROOT / "artifacts", policies=ROOT / "policies"):
        from core.model_trust import verify as verify_bundle
        try:verify_bundle(artifacts,policies)
        except Exception as exc:raise IntegrityError('Model bundle authentication failed') from exc
        art = Path(artifacts)
        read = lambda p: json.loads(Path(p).read_text())
        self.manifest = {"credit": read(art / "credit_manifest.json"), "fraud": read(art / "fraud_manifest.json"),
                         "xgb": read(art / "credit_xgb_manifest.json")}
        files = {"credit": ("credit_ebm.joblib", self.manifest["credit"]),
                 "fraud": ("fraud_ebm.joblib", self.manifest["fraud"]),
                 "xgb": ("credit_xgb.json", self.manifest["xgb"])}
        self.model_sha = {}
        for key, (name, manifest) in files.items():
            sha = _sha(art / name)
            if sha != manifest["artifacts"][name]:  # refuse before loading: a joblib file can run code
                raise IntegrityError(f"artifact does not match its manifest: {name}")
            self.model_sha[key] = sha
        for key, names in (("credit", CREDIT_FEATURES), ("fraud", FRAUD_INPUTS), ("xgb", CREDIT_FEATURES)):
            check_features(key, self.manifest[key]["features"], names)
        for kind in ("credit", "fraud"):
            assert self.manifest[kind]["selection"]["decision_model"] == "ebm"
        self.ebm = {k: joblib.load(art / f"{k}_ebm.joblib") for k in ("credit", "fraud")}
        self.xgb = xgb.Booster(model_file=str(art / "credit_xgb.json"))

        paths = {"credit": "credit-policy-v1.json", "fraud": "fraud-policy-v1.json",
                 "recs": "recs-catalogue-v1.json"}
        self.policy = {k: read(Path(policies) / v) for k, v in paths.items()}
        self.policy_sha = {k: _sha(Path(policies) / v) for k, v in paths.items()}
        for kind, users in (("credit", ("credit", "xgb")), ("fraud", ("fraud",))):
            sha = _sha_obj(read(art / f"{kind}_policy.json"))
            for user in users:
                if self.manifest[user]["policy_sha256"] != sha:
                    raise IntegrityError(f"the {user} manifest was computed under another {kind} policy")
        trained = read(art / "credit_policy.json")
        for key in ("review_pd", "decline_pd", "ccf", "lgd", "tier_el_rate_cuts"):
            assert self.policy["credit"][key] == trained[key], f"credit policy differs from training: {key}"
        trained = read(art / "fraud_policy.json")
        for key in ("verify_p", "hold_p"):
            assert self.policy["fraud"][key] == trained[key], f"fraud policy differs from training: {key}"
        self.adapters = adapters.build(self.manifest, self.model_sha, self.policy)

    # ------------------------------------------------------------ shared
    def _explain(self, kind, X):
        """Calibrated (start_logit, {feature: contribution}, total_logit) for a one-row frame."""
        model, cal = self.ebm[kind], self.manifest[kind]["calibration"]["ebm"]
        raw_terms = model.eval_terms(X)[0]
        intercept, logit = float(np.ravel(model.intercept_)[0]), float(model.decision_function(X)[0])
        if abs(intercept + float(raw_terms.sum()) - logit) > 1e-9:
            raise IntegrityError("explanation does not add up to the score")
        terms = {name: cal["a"] * float(v) for name, v in zip(model.term_names_, raw_terms)}
        start = cal["a"] * intercept + cal["b"]
        return start, terms, start + sum(terms.values())

    def dependencies(self, decision_type):
        """Everything besides the inputs that this decision depends on. Stored and signed with it, so replay can
        tell "the same bundle is loaded" from "another one is"."""
        models = {"credit": ("credit", "xgb"), "fraud": ("fraud",)}.get(decision_type, ("credit",))
        policies = {"fraud": ("fraud",), "recs": ("credit", "recs")}.get(decision_type, ("credit",))
        out = {"decision core": CORE_VERSION, "result schema": SCHEMA_VERSION}
        for name in models:
            calibration = self.manifest[name]["calibration"]
            out[f"{name} model"] = self.model_sha[name]
            out[f"{name} calibration"] = _sha_obj(calibration if name == "xgb" else calibration["ebm"])
        if "xgb" in models:
            out["xgb in use"] = "yes" if self.manifest["xgb"]["competing_models"] else "no"
        return out | {f"{name} policy": self.policy_sha[name] for name in policies}

    def _base(self, decision_type, model, policy, **extra):
        return {"decision_type": decision_type, "kind": "model", "decision_core_version": CORE_VERSION,
                "schema_version": SCHEMA_VERSION, "model_id": f"{model}-ebm", "model_sha256": self.model_sha[model],
                "policy_version": self.policy[policy]["version"], "policy_sha256": self.policy_sha[policy],
                "dependencies": self.dependencies(decision_type),
                "inputs": [], "start_points": None, "intercept_logit": None, "terms": [], "total_logit": None,
                "probability": None, "reason_ids": [], "requires_human": False, "human_review_reasons": [],
                "second_opinion": None, "risk": None, "recs": None, **extra}

    # ------------------------------------------------------------ credit
    def _credit_row(self, records, limit, account_id):
        features = features_credit(records, limit, account_id)
        X = pd.DataFrame([[features[c][0] for c in CREDIT_FEATURES]], columns=CREDIT_FEATURES, dtype=float)
        return features, X

    def _points_and_band(self, records, limit):
        _, X = self._credit_row(records, limit, "scenario")
        total = self._explain("credit", X)[2]
        return total * POINTS, credit_band(sigmoid(total), self.policy["credit"])

    def _complete(self, records, limit):
        if len(records) != 6 or not limit or limit <= 0:
            return False
        keys = {"record_id", "month", "status", "bill", "paid"}
        if any(not keys <= set(r) or any(r[k] is None for k in keys) for r in records):
            return False
        order = [int(r["month"][:4]) * 12 + int(r["month"][5:7]) for r in records]
        return order == list(range(order[0], order[0] + 6))

    def credit(self, records, limit, account_id):
        """-> {"credit": .., "risk": .., "recs": ..} for six records, oldest first."""
        policy = self.policy["credit"]
        if not self._complete(records, limit):
            missing = dict(outcome="Review", rule_fired="C0", requires_human=True,
                           human_review_reasons=["missing_record"])
            return {"credit": self._base("credit", "credit", "credit", **missing),
                    "risk": self._base("risk", "credit", "credit", outcome="Not assessed", rule_fired="C0"),
                    "recs": self._base("recs", "credit", "recs", outcome="none", rule_fired="C0",
                                       recs={"baseline_valid": False, "actions": []})}
        features, X = self._credit_row(records, limit, account_id)
        start, contributions, total = self._explain("credit", X)
        pd_value = sigmoid(total)
        band = credit_band(pd_value, policy)
        group_of = {f: g for g, fs in CREDIT_GROUPS.items() for f in fs}
        inputs = [{"name": n, "value": features[n][0], "source_ids": features[n][1]} for n in CREDIT_FEATURES]
        terms = [{"term": n, "logit_contribution": v, "points": v * POINTS, "group": group_of[n],
                  "source_ids": features[n][1]} for n, v in contributions.items()]

        second = self._second_opinion(X, pd_value, contributions)
        why_human = {"Decline": ["decline_needs_officer"], "Review": ["review_band"], "Approve": []}[band]
        if second and second["human_review"]:
            why_human = why_human + ["models_disagree"]
        credit = self._base(
            "credit", "credit", "credit", inputs=inputs, start_points=start * POINTS, intercept_logit=start,
            terms=terms, total_logit=total, probability=pd_value, outcome=band,
            rule_fired={"Approve": "C1", "Review": "C2", "Decline": "C3"}[band],
            reason_ids=top_reason_ids("credit", terms), requires_human=bool(why_human),
            human_review_reasons=why_human, second_opinion=second)

        bill, ccf, lgd = max(records[-1]["bill"], 0), policy["ccf"], policy["lgd"]
        ead = bill + ccf * max(limit - bill, 0)
        el = pd_value * lgd * ead
        cuts = policy["tier_el_rate_cuts"]
        tier = ["Low", "Medium", "High", "Very high"][sum(el / limit >= c for c in cuts)]
        risk = self._base(
            "risk", "credit", "credit", inputs=inputs, probability=pd_value, outcome=tier, rule_fired=f"tier:{tier}",
            requires_human=tier in ("High", "Very high"),
            human_review_reasons=["tier_review"] if tier in ("High", "Very high") else [],
            risk={"pd": pd_value, "lgd": lgd, "ccf": ccf, "bill": float(bill), "limit": float(limit),
                  "ead": float(ead), "el": el, "el_rate": el / limit, "tier": tier, "tier_cuts": cuts,
                  "assumed": ["lgd", "ccf"]})

        actions = recommend(records, limit, {n: features[n][0] for n in CREDIT_FEATURES}, band, tier,
                            lambda rows: self._points_and_band(rows, limit), self.policy["recs"])
        recs = self._base("recs", "credit", "recs", inputs=inputs, recs=actions, rule_fired="recs-catalogue",
                          outcome=", ".join(a["id"] for a in actions["actions"][:3]) or "none")
        return {"credit": credit, "risk": risk, "recs": recs}

    def _second_opinion(self, X, pd_value, contributions):
        manifest = self.manifest["xgb"]
        if not manifest["competing_models"]:
            return None
        data, cal = xgb.DMatrix(X), manifest["calibration"]
        margin = float(self.xgb.predict(data, output_margin=True)[0])
        other = sigmoid(cal["a"] * margin + cal["b"])
        parts = self.xgb.predict(data, pred_contribs=True)[0][:-1]
        theirs = {n: cal["a"] * float(v) * POINTS for n, v in zip(CREDIT_FEATURES, parts)}
        ours = {n: v * POINTS for n, v in contributions.items()}
        result = compare_models(pd_value, other, ours, theirs, self.policy["credit"])
        return {"model_id": "credit-xgb-monotone", "model_sha256": self.model_sha["xgb"], "probability": other,
                "band": result["second_band"], "robust": result["robust"], "human_review": result["human_review"],
                "group_differences": result.get("group_differences")}

    # ------------------------------------------------------------ fraud
    def fraud(self, application, application_id):
        policy = self.policy["fraud"]
        if any(application.get(f) is None for f in ESSENTIAL_FRAUD):
            return self._base("fraud", "fraud", "fraud", outcome="Verify", rule_fired="X0")
        features = features_fraud(application)
        X = pd.DataFrame({n: [features[n][0]] for n in FRAUD_INPUTS})
        X = X.astype({n: str if n in FRAUD_CATEGORICAL else float for n in FRAUD_INPUTS})
        start, contributions, total = self._explain("fraud", X)
        probability = sigmoid(total)
        if probability >= policy["hold_p"]:
            outcome, rule = "Hold", "X3"
        elif probability >= policy["verify_p"]:
            outcome, rule = "Verify", "X2"
        else:
            outcome, rule = "Allow", "X1"
        ids = {n: [f"{application_id}.{n}"] for n in FRAUD_INPUTS}
        group_of = {f: g for g, fs in FRAUD_GROUPS.items() for f in fs}
        terms = [{"term": n, "logit_contribution": v, "points": v * POINTS, "group": group_of[n],
                  "source_ids": ids[n]} for n, v in contributions.items()]
        return self._base(
            "fraud", "fraud", "fraud", inputs=[{"name": n, "value": features[n][0], "source_ids": ids[n]}
                                               for n in FRAUD_INPUTS],
            start_points=start * POINTS, intercept_logit=start, terms=terms, total_logit=total,
            probability=probability, outcome=outcome, rule_fired=rule, reason_ids=top_reason_ids("fraud", terms),
            requires_human=outcome == "Hold",
            human_review_reasons=["hold_needs_identity_check"] if outcome == "Hold" else [])
