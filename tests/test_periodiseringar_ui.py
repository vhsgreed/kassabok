"""Periodiseringar i UI:t: BAS-konton, återföring, status, bokslutskoppling."""
import datetime as dt
import re

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.services import (
    ValidationError,
    annulera,
    aterfor_periodisering_post,
    bokslut_status,
    forfallna_periodiseringar,
    konto_saldon,
    periodisering_status,
    resultatrapport,
    skapa_periodisering,
    sparra_ar,
)
from tests.helpers import get_org, seed_kontoplan


@pytest.fixture()
def org(db_session):
    seed_kontoplan(db_session)
    return get_org(db_session)


def _rader(ver):
    return {r.konto_nummer: (r.debet_ore, r.kredit_ore) for r in ver.rader}


@pytest.mark.parametrize("typ,rk,bk,forvantat", [
    ("forutbetald_kostnad", 5410, 1710, {1710: (1200000, 0), 5410: (0, 1200000)}),
    ("upplupen_kostnad", 6212, 2990, {6212: (1200000, 0), 2990: (0, 1200000)}),
    ("forutbetald_intakt", 3001, 2970, {3001: (1200000, 0), 2970: (0, 1200000)}),
    ("upplupen_intakt", 3001, 1790, {1790: (1200000, 0), 3001: (0, 1200000)}),
])
def test_kontering_per_typ(org, db_session, typ, rk, bk, forvantat):
    p = skapa_periodisering(db_session, org.id, typ, dt.date(2025, 12, 31), rk, bk, 1200000, "Test")
    assert _rader(p.verifikation) == forvantat
    assert periodisering_status(p) == "aktiv"


def test_forutbetald_kostnad_flyttar_kostnaden_till_nasta_ar(org, db_session):
    from app.services import create_verifikation
    create_verifikation(db_session, org.id, dt.date(2025, 12, 1), "Hyra jan", [
        {"konto_nummer": "5410", "debet": "12000"}, {"konto_nummer": "1930", "kredit": "12000"}])
    skapa_periodisering(db_session, org.id, "forutbetald_kostnad", dt.date(2025, 12, 31), 5410, 1710,
                        1200000, "Hyra januari", aterfor_datum=dt.date(2026, 1, 1))
    assert resultatrapport(db_session, org.id, 2025)["summa_kostnader"] == 0
    assert resultatrapport(db_session, org.id, 2026)["summa_kostnader"] == 1200000
    assert konto_saldon(db_session, org.id).get(1710, 0) == 0  # nollställt efter återföring


def test_aterforing_senare_och_regler(org, db_session):
    p = skapa_periodisering(db_session, org.id, "upplupen_kostnad", dt.date(2025, 12, 31), 6212, 2990, 50000, "El dec")
    assert [x.id for x in forfallna_periodiseringar(db_session, org.id, dt.date(2026, 1, 1))] == [p.id]
    with pytest.raises(ValidationError):
        aterfor_periodisering_post(db_session, p, dt.date(2025, 12, 31))  # inte efter datumet
    ver = aterfor_periodisering_post(db_session, p, dt.date(2026, 1, 1))
    assert _rader(ver) == {6212: (0, 50000), 2990: (50000, 0)}
    assert periodisering_status(p) == "aterford"
    with pytest.raises(ValidationError):
        aterfor_periodisering_post(db_session, p, dt.date(2026, 1, 2))
    # annulleras återföringen blir periodiseringen aktiv igen
    annulera(db_session, ver)
    assert periodisering_status(p) == "aktiv"


def test_annullerad_periodisering_kan_inte_aterforas(org, db_session):
    p = skapa_periodisering(db_session, org.id, "upplupen_intakt", dt.date(2025, 12, 31), 3001, 1790, 100, "x")
    annulera(db_session, p.verifikation)
    assert periodisering_status(p) == "annullerad"
    with pytest.raises(ValidationError):
        aterfor_periodisering_post(db_session, p, dt.date(2026, 1, 1))


def test_validering(org, db_session):
    with pytest.raises(ValidationError):  # intäktskonto på kostnadstyp
        skapa_periodisering(db_session, org.id, "upplupen_kostnad", dt.date(2025, 12, 31), 3001, 2990, 100, "x")
    with pytest.raises(ValidationError):  # fel balanskonto
        skapa_periodisering(db_session, org.id, "forutbetald_kostnad", dt.date(2025, 12, 31), 5410, 2990, 100, "x")
    with pytest.raises(ValidationError):  # återföring före datum
        skapa_periodisering(db_session, org.id, "upplupen_kostnad", dt.date(2025, 12, 31), 6212, 2990, 100, "x",
                            aterfor_datum=dt.date(2025, 12, 1))
    sparra_ar(db_session, org.id, 2026)
    with pytest.raises(ValidationError):  # återföringsåret låst: inget bokförs alls
        skapa_periodisering(db_session, org.id, "upplupen_kostnad", dt.date(2025, 12, 31), 6212, 2990, 100, "x",
                            aterfor_datum=dt.date(2026, 1, 1))
    assert konto_saldon(db_session, org.id) == {}


def test_bokslut_varnar_for_ej_aterforda(org, db_session):
    skapa_periodisering(db_session, org.id, "upplupen_kostnad", dt.date(2025, 12, 31), 6212, 2990, 100, "x")
    assert bokslut_status(db_session, org.id, 2025)["periodiseringar"] == 1
    assert bokslut_status(db_session, org.id, 2026)["ej_aterforda_tidigare"] == 1


# ---------- HTTP ----------
def _csrf(text):
    return re.search(r'name="csrf_token" value="([0-9a-f]+)"', text).group(1)


def test_periodiseringar_via_http():
    c = TestClient(create_app("sqlite://"), raise_server_exceptions=False)
    c.post("/register", data={"accept_terms": "1", "email": "p@x.se", "password": "hemligt123",
                              "org_name": "Per AB", "csrf_token": _csrf(c.get("/register").text)})
    tok = _csrf(c.get("/periodiseringar").text)
    r = c.post("/periodiseringar", data={"csrf_token": tok, "typ": "upplupen_kostnad", "datum": "2025-12-31",
                                         "resultat_konto": "6212 Telefoni", "balans_konto": "2990",
                                         "belopp": "1 500,00", "text": "Telia december"})
    assert r.status_code == 200 and "Periodiseringen är bokförd" in r.text and "Ej återförd" in r.text
    assert "inte återförda" in r.text  # förfallen: daterad före innevarande månad
    pid = re.search(r'/periodiseringar/(\d+)/aterfor', r.text).group(1)
    r = c.post(f"/periodiseringar/{pid}/aterfor", data={"csrf_token": tok, "datum": "2026-01-01"})
    assert "Periodiseringen är återförd" in r.text and "Återförd" in r.text
    # felaktig indata ger 400 med formuläret kvar
    r = c.post("/periodiseringar", data={"csrf_token": tok, "typ": "forutbetald_intakt", "datum": "2025-12-31",
                                         "resultat_konto": "6212", "balans_konto": "2970", "belopp": "100",
                                         "text": "Fel konto"})
    assert r.status_code == 400 and "klass 3" in r.text and 'value="Fel konto"' in r.text
