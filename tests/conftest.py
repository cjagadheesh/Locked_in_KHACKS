import copy

import pytest
from fastapi.testclient import TestClient

from api import seed
from api.main import create_app
from core.engine import Engine


@pytest.fixture(scope="session")
def engine():
    return Engine()


def records_of(name):
    p = seed.CREDIT[name]
    return [{"record_id": f"acct-{name}-{m}", "month": m, "status": s, "bill": float(b), "paid": float(q),
             "version": 1} for m, s, b, q in p["records"]], p["limit"], f"acct-{name}"


@pytest.fixture
def meera():
    return copy.deepcopy(records_of("meera"))


class Api:
    def __init__(self, app, service):
        self.client, self.service = TestClient(app), service

    def get(self, path, user="meera", **kw):
        return self.client.get(path, headers={"X-Demo-User": user}, **kw)

    def post(self, path, user="meera", body=None, **headers):
        return self.client.post(path, json=body, headers={"X-Demo-User": user, **headers})

    def inbox(self, user="meera"):
        return self.get(f"/cases/{self.case(user)}/inbox", user).json()

    def case(self, user):
        return {**seed.CREDIT, **seed.FRAUD}[user]["case_id"]

    def decision(self, kind, user="meera"):
        return next(d for d in self.inbox(user)["decisions"] if d["decision_type"] == kind)

    def sql(self, statement, *args):
        conn = self.service.connect()
        try:
            return conn.execute(statement, args).fetchall()
        finally:
            conn.close()


@pytest.fixture
def api(tmp_path, engine):
    app = create_app(str(tmp_path / "test.db"), str(tmp_path / "keys"), engine, api_key=None)
    return Api(app, app.state.build())


import pytest
@pytest.fixture(autouse=True)
def isolated_security_state(tmp_path,monkeypatch):
    monkeypatch.setenv('RETRACE_ASSISTANT_PROVIDER','ollama')
    monkeypatch.setenv('APP_ENV','test')
    monkeypatch.setenv('SECURITY_DB',str(tmp_path/'security.db'))
