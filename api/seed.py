"""Development personas. All values are made up (no dataset rows), so they are safe to share.

The final demo cases must be picked label-blind after the sealed run (plan §8.5, T35).
Reset:  python -m api.seed --reset
"""
import json

LABEL = "Fictional persona, made-up data (development)"
MONTHS = [f"2005-{m:02d}" for m in range(4, 10)]


def _months(status, bill, paid):
    return list(zip(MONTHS, status, bill, paid))


CREDIT = {
    "meera": {"case_id": "c_7f3a19", "name": "Meera", "limit": 80000, "attributes": {"sex": "female", "age": 34},
              "records": _months([0, 0, 0, 0, 0, 2], [32500, 30600, 25700, 30700, 32400, 32200],
                                 [3200, 6100, 2600, 3100, 6500, 32400])},
    "ravi": {"case_id": "c_2b8e44", "name": "Ravi", "limit": 200000, "attributes": {"sex": "male", "age": 41},
             "records": _months([-1, 0, 0, 0, -1, 1], [151900, 168600, 174200, 161100, 183700, 158200],
                                [7600, 8400, 8700, 8100, 36700, 183700])},
}
FRAUD = {
    "arjun": {"case_id": "c_91d0c6", "name": "Arjun", "attributes": {"age": 30}, "application": {
        "name_email_similarity": 0.15, "email_is_free": 1, "phone_home_valid": 0, "phone_mobile_valid": 1,
        "date_of_birth_distinct_emails_4w": 4, "prev_address_months_count": -1,
        "current_address_months_count": 90, "housing_status": "BA", "velocity_6h": 6000, "velocity_24h": 4800,
        "velocity_4w": 4900, "zip_count_4w": 2500, "bank_branch_count_8w": 1, "days_since_request": 0.02,
        "device_os": "windows", "keep_alive_session": 0, "session_length_in_minutes": 5.0,
        "device_distinct_emails_8w": 1, "foreign_request": 0, "source": "INTERNET", "payment_type": "AB",
        "has_other_cards": 0, "bank_months_count": -1, "proposed_credit_limit": 1500,
        "intended_balcon_amount": -1}},
}


def seed(conn, now):
    for user, p in CREDIT.items():
        account = f"acct-{user}"
        conn.execute("INSERT INTO person VALUES (?,?,?,?,?,?,?,?)",
                     (p["case_id"], user, p["name"], LABEL, "credit", json.dumps(p["attributes"]), account, p["limit"]))
        for month, status, bill, paid in p["records"]:
            conn.execute("INSERT INTO credit_record VALUES (?,?,?,?,?,?,?,1,?)",
                         (f"{account}-{month}", 1, p["case_id"], month, status, float(bill), float(paid), now))
    for user, p in FRAUD.items():
        conn.execute("INSERT INTO person VALUES (?,?,?,?,?,?,NULL,NULL)",
                     (p["case_id"], user, p["name"], LABEL, "fraud", json.dumps(p["attributes"])))
        conn.execute("INSERT INTO fraud_application VALUES (?,?,?,?,1)",
                     (f"app-{user}", 1, p["case_id"], json.dumps(p["application"])))


if __name__ == "__main__":
    import sys
    from pathlib import Path

    from api.main import DB_PATH, KEY_DIR, build_service

    if "--reset" in sys.argv:
        for suffix in ("", "-wal", "-shm"):
            Path(f"{DB_PATH}{suffix}").unlink(missing_ok=True)
    build_service(DB_PATH, KEY_DIR)
    print(f"database ready: {DB_PATH}")
