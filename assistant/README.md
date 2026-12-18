# Ask ReTrace

Ask ReTrace explains existing assessments and records through read-only tools. The
shared panel appears in the customer's AI assessment and the bank's ReTrace linked
customer view. It does not change records, approve applications, or make model or
review decisions. Reviewers do not receive access to the assistant.

## Provider setup

Run commands from the repository root. `RETRACE_ASSISTANT_PROVIDER` accepts `auto`
(default), `groq`, or `ollama`. `auto` selects Groq when a key is configured and
otherwise selects the existing local Ollama router. A Groq outage does not switch
providers: typed questions show a safe fallback, and the question buttons still
work without an LLM.

For local development, store the Groq key in the ignored
`.security/groq_api_key` file with mode `0600`, or supply `GROQ_API_KEY` through your
development environment. Do not put credentials in source code or command
arguments. The default key file is checked on each request; updating its contents
does not require a restart. `GROQ_API_KEY_FILE` overrides the default file and the
environment key.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-api.txt
# After storing the key securely:
chmod 600 .security/groq_api_key
.venv/bin/python -m uvicorn api.main:app --host 127.0.0.1 --port 8000
```

The default Groq model is `openai/gpt-oss-20b`. It is listed among Groq's
[production models](https://console.groq.com/docs/models) and supports the
[strict JSON schema output](https://console.groq.com/docs/structured-outputs)
used here. `GROQ_MODEL` can override it; choose a model supporting this request's
strict schema and reasoning options, then evaluate it before use.

To use local Ollama even when a Groq key exists:

```sh
ollama pull qwen3.5:4b-q4_K_M
ollama serve
# In another terminal:
RETRACE_ASSISTANT_PROVIDER=ollama .venv/bin/python -m uvicorn api.main:app --host 127.0.0.1 --port 8000
```

`RETRACE_OLLAMA` overrides `http://127.0.0.1:11434`; `RETRACE_LLM` overrides the
Ollama model. Changes to process environment settings require a restart.

For production, follow [the deployment guide](../deploy/SECURITY.md), mount an
owner-readable `0400`/`0600` secret, and set `GROQ_API_KEY_FILE` to its container
path. With the supplied Compose layout, place it under `deploy/secrets/retrace/`
and reference `/run/secrets/…`. Plain `GROQ_API_KEY` and the development key file
are not accepted in production. Optional settings in
[the environment example](../deploy/retrace.production.env.example) are commented
out; the example does not enable Groq.

## Data and authority boundary

[`groq_client.py`](groq_client.py) sends a fixed routing prompt and at most 100
allowlisted banking words extracted from the typed question, with public month
and assessment categories resolved locally. It removes numbers, URLs, email
addresses, and tokens outside that vocabulary. It does not send the raw question,
customer database rows, amounts, identifiers, assessment scores, or tool results.
The remaining vocabulary still conveys the question's topic; this minimization
does not establish anonymity or make a claim about provider retention.

Groq returns only an `intent` enum. [`router.py`](router.py) resolves the permitted
tool, assessment type, month and field locally. The authenticated API determines
the case; the model cannot select another owner. Tools use a query-only database
connection, and [`answer.py`](answer.py) fills static templates from facts and
checks every rendered value before displaying it. Suggested question buttons
bypass the model.

Strict schema compliance does not establish semantic correctness. Vocabulary
filtering can lose meaning, and a valid intent can still be wrong. Local checks
reject unsupported or inconsistent arguments, but cannot guarantee that every
answer addresses the intended question. Explanations and suggested actions do
not guarantee eligibility, future approval, or a causal effect on an assessment.

## API and verification

`POST /assistant/ask` is restricted to the signed-in person and their own case.
`POST /cases/{case_id}/assistant/ask` uses the existing reader roles: officer,
auditor and admin. Reviewer access is rejected. Both accept either a `question`
or a supported `chip`; typed questions share a limit of 20 per minute per case.
The normal service authentication rules still apply.

`GET /health/assistant` reports the selected provider, model, configuration and
reachability without returning credentials. A reachable model is not an accuracy
check. For a local demo API without a configured service key:

```sh
curl http://127.0.0.1:8000/health/assistant
curl http://127.0.0.1:8000/assistant/ask \
  -H 'Content-Type: application/json' -H 'X-Demo-User: meera' \
  -d '{"question":"Why was my application declined?"}'
.venv/bin/python -m pytest tests/test_assistant.py tests/test_local_router.py tests/test_groq_router.py -q
.venv/bin/python scripts/eval_assistant.py
```

The tests mock provider calls and check routing, access, read-only tools, payload
minimization and fallback behavior. The evaluation makes live requests to the
selected provider using synthetic questions; it requires at least 90% correct
tool/month results and a p95 latency within the router timeout. It reports the
provider and model, never the credential.
