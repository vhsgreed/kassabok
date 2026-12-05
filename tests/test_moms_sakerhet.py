"""Säkerhetsregeln: momssats vägras på balanskonton (t.ex. bank)."""
import datetime as dt

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.services import MOMS_KONTON, ValidationError, create_verifikation
from tests.helpers import get_org, seed_kontoplan


@pytest.fixture()
def client(tmp_path):
    app = create_app(f"sqlite:///{tmp_path}/t.db")
    with TestClient(app) as c:
        yield c


@pytest.fixture()
def db(db_session):
    seed_kontoplan(db_session)
    return db_session


def _org(db):
    return get_org(db)


def _db_o(org):
    return org


def _reg(c, email):
    tok = c.get("/register").cookies.get("bokfor_pre_csrf")
    r = c.post("/register", data={"accept_terms": "1", "email": email, "password": "lösenord123",
                                  "org_name": "AB", "orgnr": "", "csrf_token": tok}, follow_redirects=False)
    assert r.status_code == 303


def _bok(db, org, datum, text, rader):
    """org är redan ett Organization-objekt från fixturen."""
    return create_verifikation(db, org.id, datum, text, rader)


def test_moms_pa_bankkonto_vagras(db):
    db = db
    org = get_org(db)
    with pytest.raises(ValidationError, match="kan inte ha momssats"):
        _bok(db, org, dt.date(2026, 9, 18), "användarfel", [
            {"konto_nummer": "6230", "debet": "1020,80", "moms_sats": 25},
            {"konto_nummer": "2641", "debet": "255,20"},
            {"konto_nummer": "1930", "debet": "", "kredit": "1276", "moms_sats": 25},  # fel!
        ])


def test_moms_pa_kostnadskonto_ok(db_session):
    seed_kontoplan(db_session)
    db = db_session
    org = get_org(db)
    ver = _bok(db, org, dt.date(2026, 9, 18), "normalt", [
        {"konto_nummer": "6230", "debet": "1020,80", "moms_sats": 25},
        {"konto_nummer": "2641", "debet": "255,20"},
        {"konto_nummer": "1930", "kredit": "1276"},
    ])
    assert ver.id


def test_moms_pa_intaktskonto_ok(db_session):
    seed_kontoplan(db_session)
    db = db_session
    org = get_org(db)
    ver = _bok(db, org, dt.date(2026, 9, 18), "försäljning", [
        {"konto_nummer": "1510", "debet": "12500"},
        {"konto_nummer": "3001", "debet": "", "kredit": "10000", "moms_sats": 25},
        {"konto_nummer": "2611", "kredit": "2500"},
    ])
    assert ver.id


def test_genererade_momsrader_behaller_sats(db_session):
    """expand_moms genererar momsrad på 2641/2611 med sats — måste slippa igenom."""
    seed_kontoplan(db_session)
    db = db_session
    org = get_org(db)
    from app.services import expand_moms
    rader = expand_moms(db, [
        {"konto_nummer": "6212", "debet": "1276", "moms_sats": 25, "brutto": True},
        {"konto_nummer": "1930", "kredit": "1276"},
    ])
    ver = _bok(db, org, dt.date(2026, 9, 18), "brutto", rader)
    rader = {r.konto_nummer: r for r in ver.rader}
    assert rader[6212].moms_sats == 25
    assert rader[2641].moms_sats == 25
    assert 6212 not in MOMS_KONTON


def test_http_vagrar_moms_pa_bank(client):
    _reg(client, "bank@x.se")
    import re
    tok = re.search(r'name="csrf_token" value="([0-9a-f]+)"',
                    client.get("/verifikationer/ny").text).group(1)
    r = client.post("/verifikationer/ny", data={
        "csrf_token": tok, "datum": "2026-09-18", "text": "användarfel via HTTP",
        "rad_0_konto": "6230", "rad_0_debet": "1020,80", "rad_0_moms": "25",
        "rad_1_konto": "2641", "rad_1_debet": "255,20",
        "rad_2_konto": "1930", "rad_2_kredit": "1276", "rad_2_moms": "25",
    })
    assert r.status_code == 400 and "kan inte ha momssats" in r.text
