"""SQLite schema (plan §11.1). Records and decisions are insert-only, enforced by triggers."""
import sqlite3
from contextlib import contextmanager

SCHEMA = """
CREATE TABLE IF NOT EXISTS person(case_id TEXT PRIMARY KEY, username TEXT UNIQUE, display_name TEXT,
  persona_label TEXT, dataset TEXT, attributes_json TEXT, account_id TEXT, credit_limit REAL);
CREATE TABLE IF NOT EXISTS case_import(idempotency_key TEXT PRIMARY KEY, request_hash TEXT, case_id TEXT,
  actor TEXT, at TEXT);
CREATE TABLE IF NOT EXISTS credit_record(record_id TEXT, version INTEGER, case_id TEXT, month TEXT,
  status INTEGER, bill REAL, paid REAL, is_current INTEGER, created_at TEXT, PRIMARY KEY(record_id, version));
CREATE UNIQUE INDEX IF NOT EXISTS one_current_record ON credit_record(record_id) WHERE is_current = 1;
CREATE TABLE IF NOT EXISTS fraud_application(application_id TEXT, version INTEGER, case_id TEXT,
  fields_json TEXT, is_current INTEGER, PRIMARY KEY(application_id, version));
CREATE TABLE IF NOT EXISTS model_version(sha TEXT PRIMARY KEY, name TEXT, manifest_json TEXT);
CREATE TABLE IF NOT EXISTS policy_version(sha TEXT PRIMARY KEY, name TEXT, body_json TEXT);
CREATE TABLE IF NOT EXISTS decision(seq INTEGER PRIMARY KEY AUTOINCREMENT, decision_id TEXT UNIQUE,
  case_id TEXT, decision_type TEXT, kind TEXT, bundle_id TEXT, parent_id TEXT, inputs_json TEXT,
  result_json TEXT, verify_code TEXT UNIQUE, created_at TEXT);
CREATE TABLE IF NOT EXISTS cdr(seq INTEGER PRIMARY KEY AUTOINCREMENT, decision_id TEXT UNIQUE, case_id TEXT,
  body_canonical TEXT, body_sha256 TEXT, prev_hash TEXT, signature TEXT, issuer_key_fp TEXT);
CREATE TABLE IF NOT EXISTS fact_use(fact_kind TEXT, fact_id TEXT, fact_version INTEGER, decision_id TEXT,
  terms_json TEXT);
CREATE INDEX IF NOT EXISTS fact_lookup ON fact_use(fact_id, fact_version);
CREATE TABLE IF NOT EXISTS alert(alert_id TEXT PRIMARY KEY, case_id TEXT, record_id TEXT,
  record_version INTEGER, rule TEXT, body_json TEXT, status TEXT, created_at TEXT,
  UNIQUE(case_id, record_id, record_version, rule));
CREATE TABLE IF NOT EXISTS contest(contest_id TEXT PRIMARY KEY, case_id TEXT, decision_id TEXT, type TEXT,
  target_id TEXT, target_version INTEGER, claim_json TEXT, status TEXT, version INTEGER,
  idempotency_key TEXT UNIQUE, request_hash TEXT, from_alert_id TEXT, evidence_json TEXT, rationale TEXT,
  confirmation_ref TEXT, reviewer TEXT, new_decisions_json TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS review(id INTEGER PRIMARY KEY, contest_id TEXT, reviewer TEXT, verdict TEXT,
  confirmation_ref TEXT, rationale TEXT, at TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS one_accept ON review(contest_id) WHERE verdict = 'accept';
CREATE TABLE IF NOT EXISTS officer_action(id INTEGER PRIMARY KEY, decision_id TEXT, actor TEXT, action TEXT,
  reason TEXT, outcome TEXT, at TEXT);
CREATE TABLE IF NOT EXISTS recommendation_feedback(decision_id TEXT, action_id TEXT, reason_code TEXT, at TEXT,
  PRIMARY KEY(decision_id, action_id));
CREATE TABLE IF NOT EXISTS packet(contest_id TEXT, revision INTEGER, body_canonical TEXT, signature TEXT,
  created_at TEXT, PRIMARY KEY(contest_id, revision));
CREATE TABLE IF NOT EXISTS receipt(contest_id TEXT PRIMARY KEY, body_json TEXT, body_canonical TEXT, signature TEXT,
  issuer_key_fp TEXT);
CREATE TABLE IF NOT EXISTS audit_event(id INTEGER PRIMARY KEY AUTOINCREMENT, contest_id TEXT, type TEXT,
  actor TEXT, at TEXT, detail_json TEXT, signature TEXT);
"""

_INSERT_ONLY = ["decision", "cdr", "fact_use", "review", "packet", "audit_event", "receipt", "case_import"]
_FROZEN_COLUMNS = {"credit_record": "record_id, version, case_id, month, status, bill, paid",
                   "fraud_application": "application_id, version, case_id, fields_json"}


def connect(path):
    conn = sqlite3.connect(path, isolation_level=None, check_same_thread=False, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init(conn):
    conn.executescript(SCHEMA)
    for table in _INSERT_ONLY:
        for verb in ("UPDATE", "DELETE"):
            conn.execute(f"CREATE TRIGGER IF NOT EXISTS {table}_no_{verb} BEFORE {verb} ON {table} "
                         f"BEGIN SELECT RAISE(ABORT, '{table} is insert-only'); END")
    for table, columns in _FROZEN_COLUMNS.items():
        conn.execute(f"CREATE TRIGGER IF NOT EXISTS {table}_no_edit BEFORE UPDATE OF {columns} ON {table} "
                     f"BEGIN SELECT RAISE(ABORT, '{table} is corrected by inserting a new version'); END")
        conn.execute(f"CREATE TRIGGER IF NOT EXISTS {table}_no_delete BEFORE DELETE ON {table} "
                     f"BEGIN SELECT RAISE(ABORT, '{table} rows are never deleted'); END")


@contextmanager
def transaction(conn):
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")
