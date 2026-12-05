"""Beta-gate: villkor/integritetspolicy-sidor + accept-krav + inbjudningskod."""
import pytest
from fastapi.testclient import TestClient

from app.main import create_app


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.delenv("BOKFOR_BETA_INVITE_CODE", raising=False)
    app = create_app(f"sqlite:///{tmp_path}/t.db")
    with TestClient(app) as c:
        yield c


def test_villkor_och_integritetspolicy_renderas(client):
    r = client.get("/villkor")
    assert r.status_code == 200 and "Användarvillkor" in r.text
    r = client.get("/integritetspolicy")
    assert r.status_code == 200 and "Integritetspolicy" in r.text
    # footer länkar till båda
    r = client.get("/login")
    assert '/villkor' in r.text and '/integritetspolicy' in r.text


def test_registrering_kraver_accept(client):
    r = client.get("/register")
    tok = r.cookies.get("bokfor_pre_csrf")
    r = client.post("/register", data={
        "email": "utan-accept@x.se", "password": "lösenord123",
        "org_name": "AB", "orgnr": "", "csrf_token": tok})
    assert r.status_code == 400 and "godkänna" in r.text


def _csrf(client, path):
    r = client.get(path)
    return r.cookies.get("bokfor_pre_csrf")


def test_registrering_med_accept_fungerar(client):
    tok = _csrf(client, "/register")
    r = client.post("/register", data={
        "email": "ok@x.se", "password": "lösenord123", "accept_terms": "1",
        "org_name": "AB", "orgnr": "", "csrf_token": tok}, follow_redirects=False)
    assert r.status_code == 303, r.text[:200]


def test_inbjudningskod_gated(monkeypatch):
    # vägen läser BOKFOR_BETA_INVITE_CODE vid anropstid (env först, sen settings)
    monkeypatch.setenv("BOKFOR_BETA_INVITE_CODE", "HEM2026")
    app = create_app("sqlite://")
    c = TestClient(app)
    c.get("/register")
    tok = c.cookies.get("bokfor_pre_csrf")
    r = c.post("/register", data={
        "email": "fel-kod@x.se", "password": "lösenord123", "accept_terms": "1",
        "invite_code": "FEL", "org_name": "AB", "orgnr": "", "csrf_token": tok},
        follow_redirects=False)
    assert r.status_code == 400 and "inbjudningskod" in r.text.lower()
    tok = c.get("/register").cookies.get("bokfor_pre_csrf")
    r = c.post("/register", data={
        "email": "ratt-kod@x.se", "password": "lösenord123", "accept_terms": "1",
        "invite_code": "HEM2026", "org_name": "AB", "orgnr": "", "csrf_token": tok},
        follow_redirects=False)
    assert r.status_code == 303
