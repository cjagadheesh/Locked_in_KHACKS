# Provisional integration contracts

No training-team contract or source dataset was supplied. Confirm field names, missing-value conventions, encodings, units, temporal ordering, authentication, consent, error handling and versioning with the relevant teams before inference.

`GET /api/customers/{id}/credit-model-input` returns the 19 raw financial UCI fields, newest month first, with amounts in NT$. It is not a full model input if a training pipeline also expects demographics. `GET /api/fraud-applications/{id}/model-input` returns provisional simulated signals and their origin; newly created applications lack most signals. Neither endpoint returns a prediction. Do not send incomplete payloads to a model.

Future Sudhaar interfaces: credit, fraud and risk assessments; recommendations; decision statements; financial record lineage; dispute verification; correction impact proof. Endpoint names, payloads and authorization remain to be agreed. `SUDHAAR_BASE_URL` and `SUDHAAR_API_KEY` are reserved configuration; no external calls are made. A configured URL is not evidence of connectivity.

The provisional request endpoint `POST /api/integration/{operation}` accepts `customer_id`, explicit `consent`, and a `payload` object. Supported operation names are credit-assessment, fraud-assessment, risk-assessment, recommendations, decision-statement, lineage, dispute-verification, and correction-impact-proof. These placeholders record a deferred request and return HTTP 503 without transmitting data; they are not an agreed Sudhaar contract or a live client. Configure and enable outbound communication only after both teams agree the contract and controls.

Opening application details separate `customer_provided` from `simulated_bank_signals`. Some historical seeded applications do not yet have a detailed provenance record. Missing fields are not model-ready and must not be imputed silently.
