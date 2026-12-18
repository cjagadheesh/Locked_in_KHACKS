import os

# The suite must not reach a ReTrace that the developer has configured.
os.environ.pop("RETRACE_BASE_URL", None)
os.environ.pop("RETRACE_API_KEY", None)


import pytest
@pytest.fixture(autouse=True)
def isolated_security_state(tmp_path,monkeypatch):
    monkeypatch.setenv('RETRACE_ASSISTANT_PROVIDER','ollama')
    monkeypatch.setenv('APP_ENV','test')
    monkeypatch.setenv('SECURITY_DB',str(tmp_path/'security.db'))
