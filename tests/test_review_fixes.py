"""Regressionstester för fynden i docs/review-2026-09-18.md."""
import re

import pytest
from fastapi.testclient import TestClient

from app import models, sieimport
from app.main import create_app, se, tal
from app.services import create_verifikation, momsrapport
from tests.helpers import get_org, seed_kontoplan


@pytest.fixture()
def app():
    return create_app("sqlite://")


def _client(app):
    return TestClient(app, raise_server_exceptions=False)


def _csrf(text):
    return re.search(r'name="csrf_token" value="([0-9a-f]+)"', text).group(1)


def _register(c, email, orgnr=""):
    tok = _csrf(c.get("/register").text)
    return c.post("/register", data={"accept_terms": "1", "email": email, "password": "hemligt123",
                                     "org_name": email, "orgnr": orgnr, "csrf_token": tok},
                  follow_redirects=False)


# ---------- H4/H5: formatering ----------
def test_se_negativa_belopp():
    assert se(-150) == "-1,50"
    assert se(-1) == "-0,01"
    assert se(-123456789) == "-1 234 567,89"
    assert se(0) == "0,00"


def test_nyckeltal_heltal_formateras_inte_som_ore():
    assert tal(1.0) == "1,00"
    assert tal(None) == "–"


# ---------- H2/H3: orgnr ----------
def test_register_upptaget_orgnr_ger_400_inte_500(app):
    assert _register(_client(app), "a@x.se", "556000-0001").status_code == 303
    r = _register(_client(app), "b@x.se", "556000-0001")
    assert r.status_code == 400 and "Organisationsnumret" in r.text


def test_installningar_tomt_orgnr_i_flera_org_ger_inte_500(app):
    for email in ("c@x.se", "d@x.se"):
        c = _client(app)
        assert _register(c, email, email[0] + "56000-0009").status_code == 303
        tok = _csrf(c.get("/organisations").text)
        r = c.post("/organisations", data={"name": "X", "orgnr": "", "moms_period": "kvartal",
                                           "csrf_token": tok}, follow_redirects=False)
        assert r.status_code == 303


# ---------- register: CSRF efter valideringsfel ----------
def test_register_andra_forsoket_efter_fel_fungerar(app):
    c = _client(app)
    tok = _csrf(c.get("/register").text)
    r = c.post("/register", data={"accept_terms": "1", "email": "fel", "password": "hemligt123",
                                  "org_name": "Bolaget", "csrf_token": tok})
    assert r.status_code == 400 and 'value="Bolaget"' in r.text  # formuläret behålls
    r = c.post("/register", data={"accept_terms": "1", "email": "ratt@x.se", "password": "hemligt123",
                                  "org_name": "Bolaget", "csrf_token": _csrf(r.text)}, follow_redirects=False)
    assert r.status_code == 303


def test_juridiska_sidor_skriver_inte_over_registrerings_csrf(app):
    c = _client(app)
    tok = _csrf(c.get("/register").text)
    c.get("/villkor")  # öppnad i ny flik från registreringsformuläret
    r = c.post("/register", data={"accept_terms": "1", "email": "e@x.se", "password": "hemligt123",
                                  "org_name": "E", "csrf_token": tok}, follow_redirects=False)
    assert r.status_code == 303


# ---------- utloggning från publika sidor ----------
def test_logga_ut_fran_villkorssidan(app):
    c = _client(app)
    _register(c, "f@x.se")
    page = c.get("/villkor")
    assert "Logga ut" in page.text
    r = c.post("/logout", data={"csrf_token": _csrf(page.text)}, follow_redirects=False)
    assert r.status_code == 303


def test_modulsidor_visar_inloggad_meny(app):
    c = _client(app)
    _register(c, "g@x.se")
    assert "Logga ut" in c.get("/momsboken/").text


# ---------- H1: kontoplan per organisation ----------
def test_eget_konto_syns_inte_for_andra_org(app):
    c1, c2 = _client(app), _client(app)
    _register(c1, "h1@x.se", "556100-0001")
    _register(c2, "h2@x.se", "556100-0002")
    tok = _csrf(c1.get("/kontoplan").text)
    r = c1.post("/kontoplan", data={"nummer": "6899", "namn": "Hemligt konto", "csrf_token": tok},
                follow_redirects=False)
    assert r.status_code == 303 and "konto_skapat" in r.headers["location"]
    assert "Hemligt konto" in c1.get("/kontoplan").text
    assert "Hemligt konto" not in c2.get("/kontoplan").text
    assert "Hemligt konto" not in c2.get("/verifikationer/ny").text
    # och org 2 kan inte bokföra på det
    tok2 = _csrf(c2.get("/verifikationer/ny").text)
    r = c2.post("/verifikationer/ny", data={"csrf_token": tok2, "datum": "2026-05-01", "text": "x",
                                            "rad_0_konto": "6899", "rad_0_debet": "10",
                                            "rad_1_konto": "1930", "rad_1_kredit": "10"})
    assert r.status_code == 400 and "Okänt konto" in r.text


def test_kontoplan_felmeddelanden_visas(app):
    c = _client(app)
    _register(c, "i@x.se")
    tok = _csrf(c.get("/kontoplan").text)
    r = c.post("/kontoplan", data={"nummer": "12", "namn": "x", "csrf_token": tok})
    assert "fyra siffror" in r.text
    r = c.post("/kontoplan", data={"nummer": "1930", "namn": "x", "csrf_token": tok})
    assert "finns redan" in r.text


# ---------- verifikationsformuläret ----------
def test_valideringsfel_behaller_rader_och_datum(app):
    c = _client(app)
    _register(c, "j@x.se")
    tok = _csrf(c.get("/verifikationer/ny").text)
    r = c.post("/verifikationer/ny", data={"csrf_token": tok, "datum": "2026-02-03", "text": "Obalans",
                                           "rad_0_konto": "6212", "rad_0_debet": "100",
                                           "rad_1_konto": "1930", "rad_1_kredit": "90"})
    assert r.status_code == 400
    assert 'value="2026-02-03"' in r.text and 'value="6212"' in r.text and 'value="Obalans"' in r.text


def test_sparad_verifikation_ger_kvitto_pa_nytt_formular(app):
    c = _client(app)
    _register(c, "k@x.se")
    tok = _csrf(c.get("/verifikationer/ny").text)
    r = c.post("/verifikationer/ny", data={"csrf_token": tok, "datum": "2026-02-03", "text": "Telia",
                                           "rad_0_konto": "6212", "rad_0_debet": "100",
                                           "rad_1_konto": "1930", "rad_1_kredit": "100"})
    assert r.status_code == 200 and "bokförd" in r.text and "Ny verifikation" in r.text


def test_konto_med_namn_i_faltet_tolkas(app):
    """Tangentbordsinmatning via datalist kan skicka '1930 Bank'."""
    c = _client(app)
    _register(c, "l@x.se")
    tok = _csrf(c.get("/verifikationer/ny").text)
    r = c.post("/verifikationer/ny", data={"csrf_token": tok, "datum": "2026-02-03", "text": "x",
                                           "rad_0_konto": "6212 Telefoni", "rad_0_debet": "100",
                                           "rad_1_konto": "1930 Bank", "rad_1_kredit": "100"},
               follow_redirects=False)
    assert r.status_code == 303


def test_annullering_ger_meddelande(app):
    c = _client(app)
    _register(c, "m@x.se")
    tok = _csrf(c.get("/verifikationer/ny").text)
    r = c.post("/verifikationer/ny", data={"csrf_token": tok, "datum": "2026-02-03", "text": "fel",
                                           "rad_0_konto": "6212", "rad_0_debet": "100",
                                           "rad_1_konto": "1930", "rad_1_kredit": "100"}, follow_redirects=False)
    vid = r.headers["location"].rsplit("v", 1)[-1]
    r = c.post(f"/verifikationer/{vid}/annullera", data={"csrf_token": tok})
    assert "annullerad" in r.text.lower() and "motverifikation" in r.text


# ---------- SIE-import via UI (gav 500: org-id i stället för org) ----------
def test_sie_import_via_http(app):
    c = _client(app)
    _register(c, "n@x.se")
    tok = _csrf(c.get("/org/import/sie4").text)
    sie = "\n".join(['#FLAGGA 0', '#SIETYP 4', '#RAR 0 20260101 20261231',
                     '#VER A 1 20260105 "Kapital"', '{', '#TRANS 1930 {} 5000.00',
                     '#TRANS 2081 {} -5000.00', '}', ''])
    r = c.post("/org/import/sie4", data={"csrf_token": tok},
               files={"sie_file": ("test.se", sie.encode("cp437"), "text/plain")})
    assert r.status_code == 200 and "1 verifikationer importerade" in r.text


def test_sie_import_standard_ib_med_arsnr(db_session):
    """Riktiga SIE-filer (Fortnox/Visma) skriver '#IB 0 1930 5000.00'."""
    db = seed_kontoplan(db_session)
    org = get_org(db)
    text = "\n".join(['#SIETYP 4', '#RAR 0 20260101 20261231', '#RAR -1 20250101 20251231',
                      '#IB 0 1930 5000.00', '#IB 0 2081 -5000.00', '#IB -1 1930 1.00', ''])
    parsed = sieimport.parse_sie4(text)
    assert parsed["ib"] == {2026: {1930: 500000, 2081: -500000}, 2025: {1930: 100}}


# ---------- H6: moms på BAS-konton, 1630 är skattekontot ----------
def test_momsrapport_laser_bas_konton_och_ignorerar_skattekontot(db_session):
    import datetime as dt
    db = seed_kontoplan(db_session)
    org = get_org(db)
    create_verifikation(db, org.id, dt.date(2026, 2, 1), "Försäljning", [
        {"konto_nummer": "1930", "debet": "1120"},
        {"konto_nummer": "3002", "kredit": "1000"} if db.get(models.Konto, 3002) else {"konto_nummer": "3001", "kredit": "1000"},
        {"konto_nummer": "2621", "kredit": "120", "moms_sats": 12},
    ])
    create_verifikation(db, org.id, dt.date(2026, 2, 2), "Skatteinbetalning", [
        {"konto_nummer": "1630", "debet": "5000"},
        {"konto_nummer": "1930", "kredit": "5000"},
    ])
    m = momsrapport(db, org.id, 2026)
    assert dict(m["utgaende"]) == {12: 12000}
    assert m["summa_ingaende"] == 0  # 1630 är inte moms
    q1 = momsrapport(db, org.id, 2026, dt.date(2026, 4, 1), dt.date(2026, 6, 30))
    assert q1["summa_utgaende"] == 0


def test_rapporter_visar_utgaende_moms_som_skuld(app):
    c = _client(app)
    _register(c, "o@x.se")
    tok = _csrf(c.get("/verifikationer/ny").text)
    c.post("/verifikationer/ny", data={"csrf_token": tok, "datum": "2026-02-03", "text": "Sälj",
                                       "rad_0_konto": "1930", "rad_0_debet": "1250",
                                       "rad_1_konto": "3001", "rad_1_kredit": "1250",
                                       "rad_1_moms": "25", "rad_1_brutto": "1"})
    r = c.get("/rapporter?vy=balans&ar=2026")
    assert "2611" in r.text and "Balanserar" in r.text


def test_egen_404_sida(app):
    r = _client(app).get("/finns-inte")
    assert r.status_code == 404 and "Sidan finns inte" in r.text


def test_nyckeltal_aktiekapital_ar_eget_kapital(db_session):
    """AB: 2081 Aktiekapital räknades tidigare som kortfristig skuld."""
    import datetime as dt

    from app.services import nyckeltal
    db = seed_kontoplan(db_session)
    org = get_org(db)
    create_verifikation(db, org.id, dt.date(2026, 1, 2), "Aktiekapital", [
        {"konto_nummer": "1930", "debet": "25000"}, {"konto_nummer": "2081", "kredit": "25000"}])
    t = nyckeltal(db, org.id, 2026)
    assert t["soliditet"] == 1.0
    assert t["kassalikviditet"] is None  # inga kortfristiga skulder
