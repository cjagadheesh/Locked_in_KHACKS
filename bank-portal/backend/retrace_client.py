"""Calls the ReTrace API. The only place that reads the service key.

RETRACE_BASE_URL   e.g. http://127.0.0.1:8001
RETRACE_API_KEY    the same value ReTrace runs with (24 characters or more)

Neither may reach a browser: nothing here returns a header or the URL, and errors are rewritten.
"""
import os
import ssl
from core import security
from dataclasses import dataclass
from functools import lru_cache
from urllib.parse import urlsplit

import httpx


class RetraceError(Exception):
    """`refused` is True when ReTrace certainly stored nothing, False when that is unknown."""

    def __init__(self, status, detail, refused):
        super().__init__(detail)
        self.status, self.detail, self.refused = status, detail, refused


@dataclass(frozen=True)
class Actor:
    """Who is acting. Built from a signed-in session, never from request data."""
    id: str
    role: str
    case_id: str | None = None

    def headers(self):
        out = {"X-Actor": self.id, "X-Role": self.role}
        return out | ({"X-Case-Id": self.case_id} if self.case_id else {})


SYSTEM = Actor("mintzs-sync", "auditor")  # the portal itself, read-only: copies accepted corrections back


class Retrace:
    def __init__(self, base_url, key, transport=None):
        url = urlsplit(base_url)
        if url.scheme != "https" and url.hostname not in ("127.0.0.1", "localhost", "::1"):
            raise RetraceError(503, "ReTrace must be on this machine or use https", True)
        if security.production() and url.scheme!='https':raise RetraceError(503,'Production service traffic requires TLS',True)
        tls=ssl.create_default_context(cafile=os.getenv('RETRACE_CA_FILE'))
        cert=os.getenv('RETRACE_CLIENT_CERT_FILE');private=os.getenv('RETRACE_CLIENT_PRIVATE_KEY_FILE')
        if cert and private:tls.load_cert_chain(cert,private)
        # trust_env off: a proxy setting must not carry the key elsewhere. Redirects are not followed.
        self.http = httpx.Client(base_url=base_url, headers={"X-Service-Key": key}, timeout=20, trust_env=False,
                                 transport=transport,verify=tls)

    def call(self, method, path, actor=None, **kw):
        headers = {**(actor.headers() if actor else {}), **kw.pop("headers", {})}
        try:
            r = self.http.request(method, path, headers=headers, **kw)
        except (httpx.ConnectError, httpx.ConnectTimeout):
            raise RetraceError(503, "ReTrace is not reachable", True) from None
        except httpx.HTTPError:
            raise RetraceError(502, "ReTrace did not answer", False) from None
        if r.status_code == 401:  # about our key, not the user's session
            raise RetraceError(502, "ReTrace refused the bank's service key", True)
        if r.status_code >= 500 or r.is_redirect:
            raise RetraceError(502, "ReTrace could not complete the request", False)
        if r.status_code >= 400:
            try:
                detail = r.json()["detail"]
            except (ValueError, KeyError, TypeError):
                detail = "ReTrace refused the request"
            raise RetraceError(r.status_code, detail, True)
        return r


def configured():
    return bool(os.getenv("RETRACE_BASE_URL") and security.secret("RETRACE_API_KEY"))


@lru_cache(maxsize=1)
def _client(base_url, key):
    return Retrace(base_url, key)


def client():
    if not configured():
        raise RetraceError(503, "ReTrace is not connected", True)
    return _client(os.environ["RETRACE_BASE_URL"], security.secret("RETRACE_API_KEY"))
