"""Basic認証（BASIC_AUTH_USER / BASIC_AUTH_PASSWORD を設定したときだけ有効）。値は架空。"""

import base64

from fastapi.testclient import TestClient

from app.main import app


def _hdr(user: str, pw: str) -> dict[str, str]:
    return {"Authorization": "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode()}


def test_no_auth_when_not_configured(monkeypatch):
    monkeypatch.delenv("BASIC_AUTH_USER", raising=False)
    monkeypatch.delenv("BASIC_AUTH_PASSWORD", raising=False)
    assert TestClient(app).get("/").status_code == 200


def test_auth_required_when_configured(monkeypatch):
    monkeypatch.setenv("BASIC_AUTH_USER", "guest")
    monkeypatch.setenv("BASIC_AUTH_PASSWORD", "dummy-pass-for-test")
    c = TestClient(app)
    r = c.get("/")
    assert r.status_code == 401 and "Basic" in r.headers["www-authenticate"]
    assert c.get("/", headers=_hdr("guest", "wrong")).status_code == 401
    assert c.get("/", headers={"Authorization": "Basic !!!"}).status_code == 401
    assert c.get("/", headers=_hdr("guest", "dummy-pass-for-test")).status_code == 200
    assert c.get("/health").status_code != 401  # ヘルスチェックは除外


def test_responses_are_gzipped_with_security_headers(monkeypatch):
    monkeypatch.delenv("BASIC_AUTH_USER", raising=False)
    monkeypatch.delenv("BASIC_AUTH_PASSWORD", raising=False)
    r = TestClient(app).get("/", headers={"Accept-Encoding": "gzip"})
    assert r.status_code == 200 and r.headers["content-encoding"] == "gzip"
    assert r.headers["x-content-type-options"] == "nosniff"  # 縮めても安全用のヘッダは付く
    assert "<html" in r.text.lower()
    # 縮められないクライアントにはそのまま返す
    plain = TestClient(app).get("/", headers={"Accept-Encoding": "identity"})
    assert "content-encoding" not in plain.headers
