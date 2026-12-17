"""Credit inconsistency scanner (plan §8.4). Hits are candidates to check, never proven errors."""


def scan(records):
    """records: six monthly records, oldest first."""
    hits = []
    for i, r in enumerate(records):
        if r["status"] < 1:
            continue
        found = {"record_id": r["record_id"], "version": r.get("version", 1), "month": r["month"]}
        # A month's payment covers the previous month's bill.
        if i > 0 and records[i - 1]["bill"] > 0 and r["paid"] >= records[i - 1]["bill"]:
            hits.append({"rule": "S1", **found})
        if r["bill"] < 0:
            hits.append({"rule": "S2", **found})
    return hits
