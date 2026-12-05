"""Hårdningssvit 3: säkerhet via HTTP — CSRF, auth, sessionsförfalskning, org-isolering, XSS, SQL-injection."""
import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import models
from app.db import make_engine, make_session_factory
from app.main import create_app

SEED = Path(__file__).resolve().parents[1] / "seed" / "kontoplan.json"


@pytest.fixture()
def client(tmp_path):
    url = f"sqlite:///{tmp_path}/sec.db"
    app = create_app(url)
    with TestClient(app) as c:
        s = make_session_factory(make_engine(url))()
        for row in json.loads(SEED.read_text(encoding="utf-8")):
            n = row["nummer"]
            s.merge(models.Konto(nummer=n, namn=row["namn"], klass=n // 1000,
                                  grupp=n // 100, moms_sats=row.get("moms_sats")))
        s.commit()
        s.close()
        yield c


def _csrf(c, path):
    r = c.get(path)
    m = re.search(r'name="csrf_token" value="([0-9a-f]+)"', r.text)
    return m.group(1) if m else None


def _register(c, email, password="lösenord123", org="Test", orgnr="5561234567"):
    tok = _csrf(c, "/register")
    return c.post("/register", data={"email": email, "password": password,
                                     "accept_terms": "1",
                                     "org_name": org, "orgnr": orgnr,
                                     "csrf_token": tok}, follow_redirects=False)


def _login(c, email, password="lösenord123"):
    tok = _csrf(c, "/login")
    return c.post("/login", data={"email": email, "password": password, "csrf_token": tok},
                  follow_redirects=False)


# ---------- autentisering ----------
def test_register_login_rounta(client):
    assert _register(client, "a@x.se").status_code == 303
    client.cookies.clear()
    assert _login(client, "a@x.se").status_code == 303


def test_register_dubbelt_avvisas(client):
    _register(client, "dup@x.se")
    client.cookies.clear()
    r = _register(client, "dup@x.se")
    assert r.status_code in (400, 200)  # ej 303: ingen ny session


@pytest.mark.parametrize("pwd", ["", "kort", "123"])
def test_svagt_losenord_avvisas(client, pwd):
    r = _register(client, f"svag{len(pwd)}@x.se", password=pwd)
    assert r.status_code != 303


@pytest.mark.parametrize("email", ["inte-en-mail", "a@b", "@x.se", "a b@x.se", "a@"])
def test_ogiltig_email_avvisas(client, email):
    r = _register(client, email)
    assert r.status_code != 303


def test_login_fel_losenord_avvisas(client):
    _register(client, "b@x.se")
    client.cookies.clear()
    assert _login(client, "b@x.se", password="fel").status_code != 303


def test_login_ogiltig_email_avvisas(client):
    assert _login(client, "finns-ej@x.se").status_code != 303


def test_skyddad_sida_utan_session_redirectar(client):
    for path in ("/dashboard", "/verifikationer", "/verifikationer/ny", "/rapporter", "/kontoplan"):
        assert client.get(path, follow_redirects=False).status_code in (302, 303), path


# ---------- CSRF ----------
def test_verifikation_utan_csrf_avvisas(client):
    _register(client, "c@x.se")
    r = client.post("/verifikationer/ny", data={"datum": "2026-09-15", "text": "x"},
                    follow_redirects=False)
    assert r.status_code in (400, 403)


def test_verifikation_med_fel_csrf_avvisas(client):
    _register(client, "d@x.se")
    r = client.post("/verifikationer/ny", data={"datum": "2026-09-15", "text": "x",
                                                "csrf_token": "a" * 32}, follow_redirects=False)
    assert r.status_code in (400, 403)


def test_logout_utan_csrf_avvisas(client):
    _register(client, "e@x.se")
    r = client.post("/logout", data={"csrf_token": "b" * 32}, follow_redirects=False)
    assert r.status_code in (400, 403)


# ---------- sessionsförfalskning ----------
def test_forgjad_session_cookie_avvisas(client):
    _register(client, "f@x.se")
    forged = client.cookies.get("bokfor_session", "") + "x"
    client.cookies.set("bokfor_session", forged)
    assert client.get("/dashboard", follow_redirects=False).status_code in (302, 303)


def test_ogiltig_session_cookie_avvisas(client):
    client.cookies.set("bokfor_session", "absolut-forjfalskat-varde")
    assert client.get("/dashboard", follow_redirects=False).status_code in (302, 303)


# ---------- org-isolering ----------
def test_org_isolering(client):
    _register(client, "g1@x.se", org="Bolag Ett")
    tok = _csrf(client, "/verifikationer/ny")
    client.post("/verifikationer/ny", data={
        "datum": "2026-09-15", "text": "Bolag ett hemlighet",
        "rad_0_konto": "1930", "rad_0_debet": "5000", "rad_0_kredit": "",
        "rad_1_konto": "2018", "rad_1_debet": "", "rad_1_kredit": "5000",
        "csrf_token": tok}, follow_redirects=False)
    client.cookies.clear()
    _register(client, "g2@x.se", org="Bolag Två", orgnr="556001-0001")
    r = client.get("/verifikationer")
    assert "Bolag ett hemlighet" not in r.text
    r = client.get("/rapporter")
    assert "5 000,00" not in r.text or "hemlighet" not in r.text


# ---------- XSS: skript måste renderas escaped ----------
def test_xss_escaped_i_lista(client):
    _register(client, "h@x.se")
    tok = _csrf(client, "/verifikationer/ny")
    payload = "<script>alert(1)</script>"
    client.post("/verifikationer/ny", data={
        "datum": "2026-09-15", "text": payload,
        "rad_0_konto": "1930", "rad_0_debet": "1", "rad_0_kredit": "",
        "rad_1_konto": "2018", "rad_1_debet": "", "rad_1_kredit": "1",
        "csrf_token": tok}, follow_redirects=False)
    r = client.get("/verifikationer")
    assert "<script>alert(1)</script>" not in r.text
    assert "&lt;script&gt;" in r.text


def test_xss_escaped_i_verifikat_text_falt(client):
    _register(client, "i@x.se")
    tok = _csrf(client, "/verifikationer/ny")
    payload = '<img src=x onerror="alert(1)">'
    client.post("/verifikationer/ny", data={
        "datum": "2026-09-15", "text": payload,
        "rad_0_konto": "1930", "rad_0_debet": "2", "rad_0_kredit": "",
        "rad_1_konto": "2018", "rad_1_debet": "", "rad_1_kredit": "2",
        "csrf_token": tok}, follow_redirects=False)
    for path in ("/verifikationer", "/rapporter", "/dashboard"):
        r = client.get(path)
        assert "onerror=\"" not in r.text and "<img" not in r.text, path


# ---------- SQL-injection via formulär måste hanteras som data ----------
@pytest.mark.parametrize("injektion", [
    "'; DROP TABLE verifikationer; --",
    "' OR '1'='1",
    "1; DELETE FROM users",
    "x' UNION SELECT email, password_hash FROM users--",
])
def test_sql_injection_barnas_data(client, injektion):
    _register(client, f"j{len(injektion)}@x.se")
    tok = _csrf(client, "/verifikationer/ny")
    r = client.post("/verifikationer/ny", data={
        "datum": "2026-09-15", "text": injektion,
        "rad_0_konto": "1930", "rad_0_debet": "3", "rad_0_kredit": "",
        "rad_1_konto": "2018", "rad_1_debet": "", "rad_1_kredit": "3",
        "csrf_token": tok}, follow_redirects=False)
    assert r.status_code == 303
    assert client.get("/dashboard").status_code == 200  # tabellerna lever


# ---------- beloppsinjektion via formulär ----------
@pytest.mark.parametrize("belopp", ["1e9", "NaN", "Infinity", "-50", "0.001", "1;5"])
def test_ogiltigt_belopp_via_http_avvisas(client, belopp):
    _register(client, f"k{len(belopp)}@x.se")
    tok = _csrf(client, "/verifikationer/ny")
    r = client.post("/verifikationer/ny", data={
        "datum": "2026-09-15", "text": "belopptest",
        "rad_0_konto": "1930", "rad_0_debet": belopp, "rad_0_kredit": "",
        "rad_1_konto": "2018", "rad_1_debet": "", "rad_1_kredit": belopp,
        "csrf_token": tok}, follow_redirects=False)
    assert r.status_code in (400, 200)  # ej 303: ingen bokning skapad


# ---------- övrig webbhygien ----------
def test_hälsopunkt_öppen_utan_auth(client):
    assert client.get("/healthz").status_code == 200


def test_okand_sida_404(client):
    assert client.get("/admin/secret").status_code == 404


def test_partial_kräver_login(client):
    assert client.get("/partials/rad?index=1", follow_redirects=False).status_code in (302, 303)
