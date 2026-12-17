"""One registered adapter per decision type (plan §5.11). The core refuses to load one that does not conform."""
from core.canonical import digest
from core.features import CREDIT_FEATURES, FRAUD_INPUTS
from core.multiplicity import CREDIT_GROUPS
from core.reasons import FRAUD_GROUPS

FEATURE_SCHEMA = "1"
# never model inputs (conformance 6)
PROTECTED = {"sex", "age", "education", "marriage", "customer_age", "income", "employment_status",
             "credit_risk_score"}
FACT_KINDS = {"monthly_record", "account_limit", "application_field"}
REQUIRED = ("decision_type", "adapter_kind", "attribution_type", "model_id", "artifact_sha256",
            "feature_schema_version", "features", "protected_inputs", "target_definition", "training_data_sha256",
            "calibration_id", "metrics", "policy_version", "statement_map", "checks", "contest_paths", "fact_kinds",
            "repair_hypotheses")


class IntegrityError(RuntimeError):
    pass


def check_features(key, declared, expected):
    """Refuse a model at registration: protected inputs, or a schema the core does not produce."""
    if {n.lower() for n in declared} & PROTECTED:
        raise IntegrityError(f"{key} model is not deployable: it uses protected attributes")
    if list(declared) != list(expected):
        raise IntegrityError(f"{key} model expects different features from the decision core")


def register(adapter, expected_features):
    name = adapter.get("decision_type", "?")
    missing = [k for k in REQUIRED if k not in adapter]
    if missing:
        raise IntegrityError(f"{name} adapter manifest lacks {', '.join(missing)}")
    if adapter["feature_schema_version"] != FEATURE_SCHEMA:
        raise IntegrityError(f"{name} adapter has another feature schema version")
    check_features(name, adapter["features"], expected_features)
    grouped = sorted(f for group in adapter["statement_map"].values() for f in group)
    if grouped != sorted(expected_features):
        raise IntegrityError(f"{name} adapter does not group every feature exactly once")
    if adapter["protected_inputs"] or not adapter["fact_kinds"] or not set(adapter["fact_kinds"]) <= FACT_KINDS:
        raise IntegrityError(f"{name} adapter declares protected inputs or unknown fact kinds")
    return adapter


def build(manifest, model_sha, policy):
    """The four adapters, from the training manifests and the loaded policies."""
    def adapter(decision_type, kind, attribution, model, target, policy_key, contest_paths, repairs):
        m = manifest[model]
        fraud = model == "fraud"
        return register({
            "decision_type": decision_type, "adapter_kind": kind, "attribution_type": attribution,
            "model_id": f"{model}-ebm", "artifact_sha256": model_sha[model],
            "feature_schema_version": FEATURE_SCHEMA, "features": list(m["features"]), "protected_inputs": [],
            "target_definition": target, "training_data_sha256": m["data_sha256"],
            "calibration_id": digest(m["calibration"]["ebm"]),
            "metrics": {k: m["validation"][k] for k in ("n", "roc_auc", "pr_auc", "brier")},
            "policy_version": policy[policy_key]["version"],
            "statement_map": FRAUD_GROUPS if fraud else CREDIT_GROUPS,
            "checks": ["bias", "model_card"] if decision_type != "recs" else ["model_card"],
            "contest_paths": contest_paths,
            "fact_kinds": ["application_field"] if fraud else ["monthly_record", "account_limit"],
            "repair_hypotheses": repairs,
        }, FRAUD_INPUTS if fraud else CREDIT_FEATURES)

    default = "payment default in the next month"
    repairs = policy["credit"]["repair_hypotheses"]
    return {
        "credit": adapter("credit", "scored", "exact_additive", "credit", default, "credit", ["record_dispute"],
                          repairs),
        "risk": adapter("risk", "derived", "exact_formula", "credit", default, "credit",
                        ["record_dispute", "tier_review"], repairs),
        "recs": adapter("recs", "derived", "model_estimate", "credit", default, "recs", [], repairs),
        "fraud": adapter("fraud", "scored", "exact_additive", "fraud", "application marked as fraud", "fraud",
                         ["identity_claim"], {}),
    }
