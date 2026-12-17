# Mintzs Bank

A fictional internal banking demonstration. All names, identifiers, addresses, telephone numbers and financial records are synthetic. No real bureau or AI service is connected. **Do not use this demo with real customer data.**

## Run locally

Requires Python 3.10+ and Node.js 20+. From the project root:

```bash
python -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/uvicorn backend.main:app --reload
```

In another terminal:

```bash
cd frontend
npm install
npm run dev
```

Open http://localhost:5173. API documentation: http://localhost:8000/docs and OpenAPI: http://localhost:8000/openapi.json. On first startup the database and deterministic 50-customer dataset are created. To reset the demo, stop the backend and remove `mintzs.db` and its WAL/SHM files before restarting. The seed is in `backend/main.py`, using random seed 271828. Creating customers increases the total beyond 50 after the initial seed.

Demo users: `admin`, `officer`, `reviewer`, `auditor`; shared password: `MintzsDemo123!`. Sessions use HTTP-only cookies; set `COOKIE_SECURE=true` behind HTTPS. These are deliberately public demo credentials and must be replaced before any deployment.

## Scope and assumptions

The training team contracts and source datasets were not present. Credit exports use the 19 raw UCI financial inputs: LIMIT_BAL; PAY_0, PAY_2–PAY_6; BILL_AMT1–6; PAY_AMT1–6. Latest month maps to index 1 / PAY_0. Amounts are synthetic NT$ and statuses preserve UCI numeric codes; generated records currently use 0, 1 and 2. Other demographic inputs used by some UCI training pipelines are not included in this financial-only export. The account-opening payload contains provisional BAF-like signals; names, encodings and completeness must be agreed with the model developer. Seed values are simulated signals, not predictions. New opening applications deliberately have incomplete signal payloads and must not be used for inference.

Financial records are append-only through the correction endpoint, with original records retained and a reason, employee and timestamp. Current balances are separate account snapshots and are not recalculated from a statement correction. Bureau lookups are simulated and audited; detailed monthly history comes from bank records.

Sudhaar configuration placeholders are in `.env.example`; there is no live client or model invocation. The health endpoint always reports disconnected. API endpoints and provisional data descriptions are in the OpenAPI docs. See `CONTRACTS.md` and `CHECKLIST.md` for limitations. This prototype does not yet cover every requested workflow, visualization, or production security requirement.

## Demo scenarios, access, and opening applications

On first startup after this update, an idempotent migration adds synthetic application signals for customers MZ0039–MZ0045 and concrete repayment-status evidence for MZ0031–MZ0038 and MZ0046–MZ0050. For even-numbered customers in the evidence groups, the independent evidence differs from the seeded November record; for odd-numbered customers it supports the original. Original financial records are retained. The evidence is synthetic and is available to administrators and auditors.

Administrators and officers can operate applications; auditors have read-only access to operational data and logs. Reviewers see a limited credit application list with decision statuses masked; they cannot access customer directories, account-opening applications, audit logs, evidence, or integration requests. This is an initial blind-review policy, not a complete review workflow. Sensitive list and detail accesses are audited. Login failures are limited per username and client address within one server process; the limit is not shared across processes or durable across restarts. Browser writes from unapproved Origin headers are rejected. These measures do not make the demo production-ready.

New opening applications collect applicant-provided relationship details and simulated device/session signals separately. All BAF payloads remain provisional and must not be used for inference until the model team agrees on a complete schema. The eight `/api/integration/{operation}` interfaces record a deferred request and return 503; they do not send data externally. Actual transmission is disabled pending agreed endpoint, authentication, consent, and response contracts.

The employee navigation now contains Customers, Reviews and Integration. Customer profiles retain credit history and available account-opening dataset fields. Reviews shows existing credit applications and allows administrators and officers to record a manual approval or rejection with a required audited reason. Reviewer accounts have read-only blind access to the review queue under the current role policy. The page does not display model results until an actual integration is available.

## Customer portal (fictional demo)

With the bank backend running, start the customer portal from the sibling `customer-portal` folder (`npm install` then `npm run dev`). Open http://localhost:5174/. The shared demonstration username is `customer` and the password is `MintzsCustomer123!`. Select a fictional customer ID from the bank database to view that persona; newly created demo customers are available immediately. This deliberately shared login permits switching between fictional personas and is **not suitable for real customer data**. A real deployment requires unique customer authentication, identity proofing, secure credential management, CSRF protections, and a full security review.

Customers can view their own selected persona's credit history and applications, apply for a new loan with consent, and challenge rejected applications. New credit requests appear in the employee Reviews page. An administrator or officer's recorded manual rejection reason is visible to the customer; a model traceback is explicitly unavailable while Sudhaar is disconnected. Customer challenges are listed in the employee Reviews page for manual tracking. This is an internal demo workflow; it is not connected to Sudhaar's cases or contests API, and model/dataset-specific explanations must not be inferred until the v8 integration and contracts are verified.
