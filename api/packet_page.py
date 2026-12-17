"""Printable contest packet (plan §4.5): plain HTML with a print stylesheet. Headings are English until the
Tamil ones are reviewed. Every value is escaped; rationale and evidence references are user input."""
from html import escape

STYLE = """body{font:13px/1.45 system-ui,sans-serif;max-width:760px;margin:24px auto;padding:0 16px;color:#111}
h1{font-size:20px}h2{font-size:15px;border-bottom:1px solid #999;padding-bottom:3px;margin-top:22px}
table{border-collapse:collapse;width:100%}td,th{border:1px solid #bbb;padding:4px 7px;text-align:left;
vertical-align:top}code{font-size:11px;word-break:break-all}@media print{body{margin:0}h2{break-after:avoid}}"""


def table(rows, head=None):
    cells = lambda row, tag: "".join(f"<{tag}>{c}</{tag}>" for c in row)
    top = f"<tr>{cells(head, 'th')}</tr>" if head else ""
    return f"<table>{top}{''.join(f'<tr>{cells(r, chr(116) + chr(100))}</tr>' for r in rows)}</table>"


def render(packet, days_today):
    e = lambda v: escape(str(v if v is not None else "-"))
    contest, clock = packet["contest"], packet["clock"]
    claim = contest["claim"]
    facts = [("Contest", e(contest["contest_id"])), ("Type", e(contest["type"])), ("Status", e(contest["status"])),
             ("Case", e(contest["case_id"])), ("Item contested", e(contest["target_id"])),
             ("Submitted", e(packet["submitted_at"])), ("Days since submission (today)", e(days_today))]
    if claim:
        facts += [("Field", e(claim["field"])), ("Recorded value", e(packet["original_value"])),
                  ("Claimed value", e(claim["value"]))]
    facts.append(("Evidence references", e(", ".join(contest["evidence_refs"]) or "none")))
    records = [(e(c["body"]["decision_type"]), e(c["body"]["outcome"]), e(c["body"]["kind"]),
                e(c["body"]["issued_at"]), f"<code>{e(c['body']['decision_id'])}<br>{e(c['signature'])}</code>")
               for c in packet["cdrs"]]
    timeline = [(e(v["at"]), e(v["type"]), e(v["actor"]), e(v["detail"].get("rationale")
                 or v["detail"].get("reference"))) for v in packet["events"]]
    parts = [f"<!doctype html><html lang='en'><meta charset='utf-8'><title>Contest packet "
             f"{e(contest['contest_id'])}</title><style>{STYLE}</style><body>",
             "<h1>Contest packet</h1><p>Fictional demo data. Signed by the demo lender.</p>",
             "<h2>Claim</h2>", table(facts),
             "<h2>Signed decision records</h2>",
             table(records, ("Type", "Outcome", "Kind", "Issued", "Decision ID and signature")),
             "<h2>Timeline</h2>", table(timeline, ("When", "Step", "By", "Note"))]
    if packet["alert"]:
        parts += ["<h2>Alert that led to this contest</h2>", f"<p>{e(packet['alert']['message']['en'])}</p>"]
    if packet["receipt"]:
        parts += ["<h2>Correction Impact Proof</h2>", f"<p>{e(packet['receipt']['body']['proof']['sentence']['en'])}</p>"
                  if packet["receipt"]["body"]["proof"] else "<p>No credit comparison for this correction.</p>",
                  f"<p><code>{e(packet['receipt']['signature'])}</code></p>"]
    parts += ["<h2>Time limits</h2>", f"<p>{e(clock['note'])}</p>",
              "<h2>Letter to the grievance desk</h2>", f"<p>{e(packet['letter']['en'])}</p>",
              "<h2>Verification</h2>",
              f"<p>Issuer key <code>{e(packet['issuer_key_fp'])}</code><br>Packet signature "
              f"<code>{e(packet['packet_signature'])}</code></p></body></html>"]
    return "".join(parts)
