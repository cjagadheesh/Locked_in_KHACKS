# Loan consensus workflow

1. A customer submits a loan with consent. The bank saves the request and queues a ReTrace assessment.
2. The bank automatically links the credit account to ReTrace internally. There is no manual import page.
3. ReTrace scores current financial records with the existing calibrated EBM and XGBoost artifacts.
4. Both return Approve: final Approved. Both return Decline: final Rejected. Different bands, a Review band, or a missing second model: Under human review.
5. A separate reviewer session sees a random loan-review reference, amount, tenure, credit limit and the financial records used for the assessment. No customer or account identity, loan purpose, demographics, AI scores, model decisions or predicted impact is returned.
6. Only the reviewer can submit the human verdict through the loan-review endpoint. Version checks reject stale verdicts; the reason is shown to the customer and recorded in the audit log.

Risk is supporting information and does not create another review for the same application. Existing standalone model assessments retain their original officer policies; the consensus policy applies specifically to the loan application outcome. Signed model outputs are not rewritten. Record disputes remain separate from application challenges.

The bank calls `POST /cases/{case_id}/loan-assessment` with a unique `request_id`. ReTrace stores the consensus result atomically alongside its new model decisions. Repeated requests return the same result. Technical failures remain pending, with an authorized bank retry action, rather than becoming human-review verdicts.

Human queue: `GET /api/loan-reviews`; evidence: `GET /api/loan-reviews/{review_id}`; verdict: `POST /api/loan-reviews/{review_id}/verdict` with `version`, `outcome` (Approved or Rejected), and `reason`. All three require the reviewer role. Staff who can view customer identity and model assessments cannot make the blind loan verdict under that same session.

No external agent or agent key is used. No model retraining or thresholds were changed. The existing models assess historical credit risk from six consecutive monthly records and the credit limit; they do not estimate affordability for a proposed amount or tenure. These are available as evidence for a human reviewer.
