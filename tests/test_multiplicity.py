from core.features import CREDIT_FEATURES
from core.multiplicity import CREDIT_GROUPS, compare_models, credit_band

POLICY = {"version": "v1", "review_pd": 0.2, "decline_pd": 0.4}
ZERO = {f: 0.0 for f in CREDIT_FEATURES}


def test_groups_cover_every_feature_once():
    assert sorted(f for fs in CREDIT_GROUPS.values() for f in fs) == sorted(CREDIT_FEATURES)


def test_t28_agreement_is_robust_without_review():
    result = compare_models(0.05, 0.19, ZERO, ZERO, POLICY)
    assert result["robust"] and not result["human_review"] and "group_differences" not in result


def test_t29_disagreement_goes_to_a_person_with_group_differences():
    result = compare_models(0.5, 0.3, {**ZERO, "util_latest": 1.0}, ZERO, POLICY)
    assert result["human_review"] and result["group_differences"][0]["group"] == "Balance use"


def test_t30_shared_thresholds_and_equality_is_stricter():
    assert [credit_band(p, POLICY) for p in (0.2, 0.4)] == ["Review", "Decline"]
    assert compare_models(0.4, 0.4, ZERO, ZERO, POLICY)["policy_version"] == "v1"
