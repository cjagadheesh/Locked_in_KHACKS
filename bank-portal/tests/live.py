"""Runs both backends as real processes with temporary databases and a temporary signing key.

Needs ReTrace's own environment (../.venv by default, or RETRACE_PYTHON); the live tests are skipped without it.
"""
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[2]
PYTHON = Path(os.environ.get("RETRACE_PYTHON", ROOT / ".venv" / "bin" / "python"))
needs_retrace = pytest.mark.skipif(not PYTHON.exists(), reason="ReTrace's environment is not installed")
KEY = secrets.token_hex(24)
CONTRACT = json.loads((ROOT / "bank-portal" / "contracts" / "retrace-openapi.json").read_text())


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Server:
    def __init__(self, python, app, cwd, log, ready, env):
        self.port, self.log = free_port(), log
        self.url, self.ready = f"http://127.0.0.1:{self.port}", ready
        self.args = [str(python), "-m", "uvicorn", app, "--host", "127.0.0.1", "--port", str(self.port)]
        self.cwd, self.env = cwd, {**{k: v for k, v in os.environ.items() if not k.startswith("RETRACE_")}, **env}

    def start(self):
        self.process = subprocess.Popen(self.args, cwd=self.cwd, env=self.env, stdout=self.log.open("a"),
                                        stderr=subprocess.STDOUT)
        for _ in range(240):
            try:
                httpx.get(self.url + self.ready, timeout=5)
                return self
            except httpx.HTTPError:
                assert self.process.poll() is None, self.log.read_text()[-3000:]
                time.sleep(0.25)
        raise AssertionError("did not start: " + self.log.read_text()[-3000:])

    def stop(self):
        self.process.terminate()
        self.process.wait(20)


@pytest.fixture(scope="module")
def servers(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("live")
    retrace = Server(PYTHON, "api.main:app", ROOT, tmp / "retrace.log", "/keys/issuer", {
        "RETRACE_API_KEY": KEY, "RETRACE_DB": str(tmp / "retrace.db"), "RETRACE_KEY_DIR": str(tmp / "keys"),
        "RETRACE_OLLAMA": "http://127.0.0.1:9"})  # no language model: Ask ReTrace must work without one
    portal = Server(sys.executable, "backend.main:app", ROOT / "bank-portal", tmp / "portal.log", "/openapi.json", {
        "DATABASE_URL": f"sqlite:///{tmp / 'mintzs.db'}", "RETRACE_BASE_URL": retrace.url, "RETRACE_API_KEY": KEY})
    started = []
    try:
        for s in (retrace, portal):
            started.append(s.start())
        yield retrace, portal
    finally:
        for s in started:
            s.stop()


def operation(method, path):
    """The contract entry for a request. The most literal route wins."""
    path, found = path.partition("?")[0], []
    for template, item in CONTRACT["paths"].items():
        if method.lower() in item and re.fullmatch(re.sub(r"\{\w+\}", "[^/]+", template), path):
            found.append((template.count("{"), template, item[method.lower()]))
    return min(found, key=lambda f: f[0])[1:] if found else (None, None)


class Browser:
    """Keeps every response so the test can check what was ever shown, and checks each against the API contract."""
    seen, covered = [], set()

    def __init__(self, portal, name, path, body):
        self.http, self.name = httpx.Client(base_url=portal.url, timeout=60), name
        assert self.http.post(path, json=body).status_code == 200

    def __call__(self, method, path, body=None, status=200):
        r = self.http.request(method, path, json=body)
        Browser.seen.append((self.name, path, r.text + str(r.headers)))
        assert r.status_code == status, (self.name, method, path, r.status_code, r.text[:400])
        template, op = operation(method, path)
        if op and "x-roles" in op:
            assert str(status) in op["responses"], (template, status)
            if status in (401, 403):
                return r.json()
            Browser.covered.add((method, template))
            if "json" in r.headers["content-type"]:
                schema = op["responses"][str(status)]["content"]["application/json"]["schema"]
                Draft202012Validator({**schema, "components": CONTRACT["components"]}).validate(r.json())
        return r.json() if "json" in r.headers["content-type"] else r.text


def employee(portal, user):
    return Browser(portal, user, "/api/auth/login", {"username": user, "password": "MintzsDemo123!"})


def customer(portal, cid):
    return Browser(portal, cid, "/api/customer-portal/login",
                   {"username": "customer", "customer_id": cid, "password": "MintzsCustomer123!"})


MINE, STAFF = "/api/customer-portal/retrace", "/api/retrace"


def by_type(inbox):
    return {d["decision_type"]: d for d in inbox["decisions"]}
