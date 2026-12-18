# Live model playground for the jury

A separate local website that computes fresh predictions using the **same `core.engine.Engine` and `core.loan_consensus.decide`** as ReTrace. Portal mode follows real local demo applications through authenticated read-only bank APIs. It never opens a portal database or changes applications, records, models or decisions. Independent what-if mode still works without the portal servers.

From the repository root:

```bash
.venv/bin/python -m uvicorn server:app --app-dir jury-playground --host 127.0.0.1 --port 8005
```

Open http://localhost:8005. **Portal applications** is the default mode:

1. Run the bank API on port 8002 and ReTrace on 8000 with their existing matching service credentials.
2. Sign in as **admin or officer** at http://localhost:5173. Use localhost (not a mix of localhost and 127.0.0.1) for the browser URLs so the existing HTTP-only staff session cookie is available to the lab. No service key or password is copied into the lab.
3. Apply at http://localhost:5174. The lab polls every five seconds and follows the newest application automatically. Turn off follow or select an earlier application to keep it pinned.
4. Expand **Raw computation** to inspect the exact financial snapshot, feature vector, raw contributions, original recorded output, decision ID, signatures and replay match. Pending applications wait; expired sessions and model/integrity mismatches show an error instead of a fabricated result.

The raw contributions are a **fresh replay** of the original signed assessment, not a claim that the original execution trace was stored. The complete credit output, model dependency hashes and routing must match before results are displayed. Later financial edits do not replace the assessment snapshot. Current application status is shown separately from the original AI route, so a later human verdict does not appear to change what the models originally computed.

Blind reviewers and customer sessions cannot access these model endpoints. Staff opening a computation are recorded as having accessed the customer and become ineligible for that customer's independent blind review. The lab rejects non-loopback clients, untrusted hosts and production mode. Keep port 8005 local; do not publish this demo tool. The bank connection defaults to http://127.0.0.1:8002 and can be changed to another loopback HTTP service using MODEL_LAB_BANK_URL.

Select **What-if playground** to use a prepared synthetic case and press **Run live inference**. Edit financial inputs and compare probabilities. These independent runs are clearly separated from application assessments and never update a portal. Changing a value does not guarantee a changed result: these are trained models, not scripted outcomes.

The three presets exercise actual approval, rejection and model disagreement with the current checked-in artifacts. Their names describe the prepared inputs; the displayed predictions and routing always come from live inference. A model update can change those results. “Review” bands and missing second opinions route to a human under the existing consensus policy.

The live-computation drawer contains inputs, the exact ordered feature vector, uncalibrated model outputs, calibration coefficients, calibrated probabilities, EBM terms, XGBoost native TreeSHAP contributions (including bias), routing, thresholds, timings, dependency hashes and the complete unmodified core output. Every response checks contribution sums and matches both probabilities against the production core. Calibration is `sigmoid(a × raw logit + b)`; probability is estimated next-month default probability, not approval confidence. TreeSHAP contributions are explanations of the margin, not an animation of individual tree execution.

The lab deliberately uses credit history and the credit limit only, matching the existing core. Loan amount and tenure are application context, not features of these trained models. It does not estimate loan affordability or issue decisions. Keep the demo fictional and bound to localhost; it is not a production banking interface.

Test (from the repository root):

```bash
.venv/bin/python -m pytest jury-playground/test_playground.py -q
```

## Animated terminal dashboard

No terminal packages to install. Run from the repository root in a terminal window:

```bash
.venv/bin/python jury-playground/terminal.py
```

Enlarge the terminal to at least 92 columns × 35 rows. Both models compute freshly on startup. Keys: **1** approval, **2** rejection, **3** disagreement, **R** recompute, **J** expand full raw JSON, arrow/PageUp/PageDown keys to scroll JSON, **Q** quit. Each case selection starts a fresh inference. Contributions are revealed after computation; the animation is not a fabricated per-tree execution trace. Runtime is measured separately from the reveal animation.

For ordinary terminal output or a raw JSON run:

```bash
.venv/bin/python jury-playground/terminal.py --plain --case rejection
.venv/bin/python jury-playground/terminal.py --json --case disagreement
```

The terminal uses the same independent computation module as the webpage; no web server needs to be running.
