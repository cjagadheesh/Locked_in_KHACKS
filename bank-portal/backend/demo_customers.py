"""Adds five made-up customers whose records tell five ReTrace stories. Run once, when wanted; safe to repeat:

    python -m backend.demo_customers        (same DATABASE_URL as the backend)

Every value is invented and marked as such in the record source. Nothing here says what a model will answer:
tests/test_retrace_demo_live.py scores them with the real models and checks that each story still holds.
"""
import json

from backend.main import DEMO_CONTRACT, OpeningDetails, AccountApplication, FraudSignal, Account, Address, CreditRecord, Customer, Evidence, SessionLocal, now  # first: it loads the rest
from backend.customer_portal import CustomerCredential

MONTHS = [f"2026-{m:02}" for m in range(6, 12)]
# `evidence` is (month, true repayment status): the bank's simulated independent statement for the reviewer.
# A complete synthetic application. This is independent of the provisional bank fields.
APPLICATION = {
    "name_email_similarity": 0.15,
    "email_is_free": 1,
    "phone_home_valid": 0,
    "phone_mobile_valid": 1,
    "date_of_birth_distinct_emails_4w": 4,
    "prev_address_months_count": -1,
    "current_address_months_count": 90,
    "housing_status": "BA",
    "velocity_6h": 6000,
    "velocity_24h": 4800,
    "velocity_4w": 4900,
    "zip_count_4w": 2500,
    "bank_branch_count_8w": 1,
    "days_since_request": 0.02,
    "device_os": "windows",
    "keep_alive_session": 0,
    "session_length_in_minutes": 5.0,
    "device_distinct_emails_8w": 1,
    "foreign_request": 0,
    "source": "INTERNET",
    "payment_type": "AB",
    "has_other_cards": 0,
    "bank_months_count": -1,
    "proposed_credit_limit": 1500,
    "intended_balcon_amount": -1
}

CUSTOMERS = {
    "MZ9005": {
        "story": "Synthetic application with an independent identity check.",
        "name": "Arjun Rao", "dob": "1996-03-15", "gender": "Male", "limit": 1500,
        "status": [], "bill": [], "paid": [], "evidence": None, "application": APPLICATION},
    "MZ9001": {
        "story": "Proactive alert: the October payment covered the September bill, yet October is recorded as late. "
                 "The inbox opens on the alert, before anyone complains.",
        "name": "Leela Varma", "dob": "1988-03-14", "gender": "Female", "limit": 100000,
        "status": [0, 0, 0, 0, 2, 0], "bill": [46200, 47800, 48500, 49100, 50300, 51200],
        "paid": [4100, 5200, 4900, 5100, 49100, 5600], "evidence": ("2026-10", -1)},
    "MZ9002": {
        "story": "A wrong record decides the outcome: the October bill was paid in full in November, but November is "
                 "recorded as two months late.",
        "name": "Farhan Qadri", "dob": "1981-11-02", "gender": "Male", "limit": 100000,
        "status": [0, 0, 0, 0, 0, 2], "bill": [42300, 43900, 45100, 44600, 46800, 44200],
        "paid": [4200, 3900, 5100, 6300, 4700, 46800], "evidence": ("2026-11", -1)},
    "MZ9003": {
        "story": "The two models read one genuine late month differently, so a person decides. Nothing is wrong with "
                 "the records.",
        "name": "Elias Thomas", "dob": "1975-07-21", "gender": "Male", "limit": 300000,
        "status": [0, 0, 0, 1, 0, 0], "bill": [56800, 55400, 57200, 57600, 57900, 57500],
        "paid": [5100, 10300, 11500, 2700, 11500, 6400], "evidence": None},
    "MZ9004": {
        "story": "An honest limit: June really was recorded wrongly and is corrected, but July was late too, so the "
                 "outcome stays the same and the proof says so.",
        "name": "Noor Haddad", "dob": "1993-01-30", "gender": "Female", "limit": 80000,
        "status": [2, 2, 0, 0, 0, 0], "bill": [38400, 39200, 39900, 40500, 41200, 41800],
        "paid": [1900, 2000, 1800, 2100, 1900, 2000], "evidence": ("2026-06", 0)},
}


def add(db, cid, c):
    number, account = cid[2:], f"CA0{cid[2:]}"
    db.add(Customer(id=cid, pan=f"MZDEM{number}", name=c["name"], dob=c["dob"], gender=c["gender"],
                    email=f"demo{number}@example.test", mobile=f"555019{number}", education="Graduate",
                    marital_status="Single", employment="Salaried", monthly_income=60000, cibil=None,
                    customer_since="2019-04-15", kyc_status="Verified", scenario=f"ReTrace demo: {c['story']}"))
    db.flush()
    db.add(Address(customer_id=cid, address=f"{number} Fictional Avenue, New Avalon"))
    db.add(Account(id=account, customer_id=cid, credit_limit=c["limit"], outstanding=c["bill"][-1] if c["bill"] else 0, status="Active"))
    db.flush()
    if "application" in c:
        application = AccountApplication(customer_id=cid, applicant_name=c["name"], email=f"demo{number}@example.test",
                                         status="Submitted", kyc_status="Verified", created_at=now(), source="ReTrace fixture")
        db.add(application)
        db.flush()
        db.add(OpeningDetails(application_id=application.id, customer_provided="{}",
                              bank_signals=json.dumps(c["application"]), contract_status=DEMO_CONTRACT))
        db.add(FraudSignal(application_id=application.id, data=json.dumps(c["application"])))
        db.add(Evidence(customer_id=cid, correct_value="matched", description="Simulated branch identity check"))
    for month, status, bill, paid in zip(MONTHS, c["status"], c["bill"], c["paid"]):
        db.add(CreditRecord(customer_id=cid, account_id=account, month=month, bill=bill, payment=paid, version=1,
                            repayment_status=status, source="synthetic demo", created_at=now()))
    if c["evidence"]:
        month, true = c["evidence"]
        db.add(Evidence(customer_id=cid, correct_value=str(true), description=(
            f"Simulated independent statement for account {account}, {month}, repayment_status. "
            f"Original bank value: {c['status'][MONTHS.index(month)]}. ")))
    shared = db.query(CustomerCredential).first()  # the demo portal's one shared password
    db.add(CustomerCredential(customer_id=cid, password_hash=shared.password_hash))


def main():
    with SessionLocal() as db:
        for cid, c in CUSTOMERS.items():
            new = db.get(Customer, cid) is None
            if new:
                add(db, cid, c)
                db.commit()
            print(f"{cid} {'added' if new else 'already there'}: {c['story']}")


if __name__ == "__main__":
    main()
