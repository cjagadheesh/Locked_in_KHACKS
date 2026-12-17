# Live model playground for the jury

A separate local website that computes fresh predictions using the **same `core.engine.Engine` and `core.loan_consensus.decide`** as ReTrace. It does not open a database, call the portals, submit applications, or modify models. It has no dependency on the bank/ReTrace servers being running.

From the repository root:

```bash
.venv/bin/python -m uvicorn server:app --app-dir jury-playground --host 127.0.0.1 --port 8005
```

Open http://localhost:8005. Select a prepared synthetic case and press **Run live inference**. Edit the credit limit, monthly bills, payments or repayment status, then run again. Compare probabilities against the previous run. Changing a value does not guarantee a changed result: these are trained models, not scripted outcomes.

The three presets exercise actual approval, rejection and model disagreement with the current checked-in artifacts. Their names describe the prepared inputs; the displayed predictions and routing always come from live inference. A model update can change those results. “Review” bands and missing second opinions route to a human under the existing consensus policy.

The live-computation drawer contains inputs, the exact ordered feature vector, uncalibrated model outputs, calibration coefficients, calibrated probabilities, EBM terms, XGBoost native TreeSHAP contributions (including bias), routing, thresholds, timings, dependency hashes and the complete unmodified core output. Every response checks contribution sums and matches both probabilities against the production core. Calibration is `sigmoid(a × raw logit + b)`; probability is estimated next-month default probability, not approval confidence. TreeSHAP contributions are explanations of the margin, not an animation of individual tree execution.

The lab deliberately uses credit history and the credit limit only, matching the existing core. It does not estimate loan affordability or approve an actual loan. Inputs are synthetic; keep the demo bound to localhost. It is an isolated development demo, not an authenticated banking service.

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
