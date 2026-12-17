# Source trace, correction story and fairness evidence

The current update implements improvements 1, 5 and 3 only. No simulator, comprehension study or additional decision model is introduced.

## Source tracing

The owner-protected `/statements/{decision_id}/sources` endpoint returns the exact stored feature-to-source graph. Both portals expand each explanation reason and every additional contributing factor into the exact source references and six-month records in the signed assessment snapshot. Credit records show record ID, month and version. Credit-limit/application facts are distinguished from monthly records. A customer can select **This record is wrong** on a source row; the existing ReTrace dispute form receives its record ID and target version. Old assessments keep old source versions; stale corrections are still refused by ReTrace. This never changes an application outcome directly.

## Correction history

`GET /contests/{id}/story` (ReTrace) and the bank/customer proxies `/api/retrace/disputes/{id}/story` and `/api/customer-portal/retrace/disputes/{id}/story` show submission, evidence, independent verdict, commit, recomputation and proof verification. Customer ownership is enforced. Reviewers cannot access this route; bank access is limited to admin/officer/auditor and logged as identified customer exposure. The original loan/dispute review controls remain unchanged.

The history checks both canonical content equality and issuer signatures on the packet and correction receipt. Invalid proof bodies are withheld. Original and recomputed assessments expose signature, chain and replay checks. A re-scored credit recommendation is not an automatic reversal of a historical loan decision. The full signed packet remains downloadable through the existing endpoint.

## Fairness evidence

`GET /fairness/report` and `/api/retrace/fairness/report` are staff-only, excluding blind reviewers. Existing measured EBM validation false-decline rates by sex and age are read from the current manifest. The dashboard states the correct denominator (non-defaulting records), counts, pointwise Wilson 95% intervals, sample warnings and gaps in percentage points. These EBM-only error rates are not presented as final consensus rejection rates or evidence that discrimination has been proved/removed.

No completed sealed-test report or raw training dataset is present in this checkout. No held-out results are invented or computed from fictional portal customers. The dashboard displays this absence explicitly. The guarded `training.evaluate` pipeline now also exports consensus approval/rejection/review rates, false rejection among non-defaulting records, false approval among defaulting records and EBM/XGBoost reliability bins/Brier scores by sex and age, with denominators and intervals. Existing unseal, dataset-hash, freeze and rerun controls remain in place. Use the original dataset and the documented evaluator when those prerequisites are available; do not tune on the test fold.

Only completed sealed credit runs whose recorded dependency hashes exactly match the active engine are shown as current held-out evidence. An older or mismatched report is not reused. Group calibration and approval fields remain unavailable until that report exists. Protected attributes are audit dimensions, not model inputs; possible proxy bias still requires analysis. Intervals are not adjusted for multiple comparisons and no fairness conclusion follows from a small gap alone.
