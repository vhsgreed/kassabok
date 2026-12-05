"""Week-1 core tests: balans, oföränderlighet/annulering, auth, kontoplan-integritet."""
import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import create_app

SEED = Path(__file__).resolve().parents[1] / "seed" / "kontoplan.json"


@pytest.fixture()
def client(tmp_path):
    app = create_app(f"sqlite:///{tmp_path}/w1.db")
    with TestClient(app) as c:
        from app import models
        from app.db import make_engine, make_session_factory

        s = make_session_factory(make_engine(f"sqlite:///{tmp_path}/w1.db"))()
        for row in json.loads(SEED.read_text(encoding="utf-8")):
            n = row["nummer"]
            s.merge(models.Konto(nummer=n, namn=row["namn"], klass=n // 1000,
                                 grupp=row.get("grupp", n // 100), moms_sats=row.get("moms_sats")))
        s.commit()
        s.close()
        yield c


def _register(c, email="karl@example.se", org="Karls Enskilda", orgnr="5561234567"):
    r = c.get("/register")
    tok = r.cookies.get("bokfor_pre_csrf")
    return c.post("/register", data={"email": email, "password": "lösenord123",
                                     "accept_terms": "1",
                                     "org_name": org, "orgnr": orgnr, "csrf_token": tok},
                  follow_redirects=False)


def _csrf(html: str) -> str:
    m = re.search(r'name="csrf_token" value="([0-9a-f]+)"', html)
    return m.group(1) if m else ""


def test_kontoplan_integrity():
    data = json.loads(SEED.read_text(encoding="utf-8"))
    nums = [r["nummer"] for r in data]
    assert len(nums) == len(set(nums))
    assert 300 <= len(nums) <= 600  # 2026-09-21: BAS-verifierad kontoplan
    assert all(1000 <= n <= 9999 and 1 <= n // 1000 <= 9 for n in nums)
    for viktigt in (1910, 1930, 2611, 2640, 3001, 3002, 3003, 4000, 5410, 6212, 6590, 7840, 8999):
        assert viktigt in nums, f"nyckelkonto {viktigt} saknas"


def test_register_login_logout_flow(client):
    r = _register(client)
    assert r.status_code == 303, r.text
    assert client.get("/dashboard").status_code == 200
    tok = _csrf(client.get("/verifikationer/ny").text)
    r = client.post("/logout", data={"csrf_token": tok}, follow_redirects=False)
    assert r.status_code == 303
    r = client.get("/dashboard", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"


def test_verifikation_balans_tvingas(client):
    _register(client)
    tok = _csrf(client.get("/verifikationer/ny").text)
    r = client.post("/verifikationer/ny", data={
        "csrf_token": tok, "datum": "2026-09-15", "text": "Obalans",
        "rad_0_konto": "6212", "rad_0_debet": "1000", "rad_0_kredit": "", "rad_0_moms": "25",
        "rad_1_konto": "1930", "rad_1_debet": "", "rad_1_kredit": "500", "rad_1_moms": ""})
    assert r.status_code == 400 and "balanserar inte" in r.text
    # balanserad: inköp 1000 + ingående moms 250 -> bank 1250
    r = client.post("/verifikationer/ny", data={
        "csrf_token": tok, "datum": "2026-09-15", "text": "Internet september 25%",
        "rad_0_konto": "6212", "rad_0_debet": "1000", "rad_0_kredit": "", "rad_0_moms": "25",
        "rad_1_konto": "2640", "rad_1_debet": "250", "rad_1_kredit": "", "rad_1_moms": "",
        "rad_2_konto": "1930", "rad_2_debet": "", "rad_2_kredit": "1250", "rad_2_moms": ""})
    assert r.status_code == 200  # redirect följs till listan
    assert "Internet september 25%" in client.get("/verifikationer").text


def test_verifikation_immutability_via_annulment(client):
    """Oföränderlighet: felaktig verifikation annulleras med motverifikation."""
    _register(client)
    tok = _csrf(client.get("/verifikationer/ny").text)
    client.post("/verifikationer/ny", data={
        "csrf_token": tok, "datum": "2026-09-15", "text": "Fel bokning",
        "rad_0_konto": "6212", "rad_0_debet": "500", "rad_0_kredit": "", "rad_0_moms": "",
        "rad_1_konto": "1930", "rad_1_debet": "", "rad_1_kredit": "500", "rad_1_moms": ""})
    lista = client.get("/verifikationer").text
    vid0 = re.search(r'href="/verifikationer/(\d+)"', lista).group(1)
    page = client.get(f"/verifikationer/{vid0}").text  # annullera-knappen finns på detaljsidan
    m = re.search(r'action="/verifikationer/(\d+)/annullera"', page)
    vid = int(m.group(1))
    r = client.post(f"/verifikationer/{vid}/annullera", data={"csrf_token": tok}, follow_redirects=False)
    assert r.status_code == 303
    page = client.get("/verifikationer").text
    assert "Annullerad" in page
    assert page.count('<tr id="v') == 2  # original + motverifikation


def test_csrf_kravs(client):
    _register(client, email="csrf@example.se")
    r = client.post("/verifikationer/ny", data={
        "csrf_token": "dålig", "datum": "2026-09-15", "text": "ingen csrf",
        "rad_0_konto": "1930", "rad_0_debet": "", "rad_0_kredit": "100", "rad_0_moms": "",
        "rad_1_konto": "3001", "rad_1_debet": "100", "rad_1_kredit": "", "rad_1_moms": ""},
        follow_redirects=False)
    assert r.status_code == 403  # redirect, ingen verifikation skapas
    assert client.get("/verifikationer").text.count('<tr id="v') == 0


def test_kort_losenord_avvisas(client):
    r = client.get("/register")
    tok = r.cookies.get("bokfor_pre_csrf")
    r = client.post("/register", data={"email": "kort@example.se", "password": "kort",
                                       "accept_terms": "1",
                                       "org_name": "Kort AB", "orgnr": "", "csrf_token": tok})
    assert r.status_code == 400 and "minst 8" in r.text
