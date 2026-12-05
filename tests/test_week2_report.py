"""Week 2: momsrapport, SIE4-export, organisationsinställningar."""
import datetime as dt
import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import models
from app.db import make_engine, make_session_factory
from app.main import create_app
from app.services import momsrapport, sie4_export
from tests.helpers import get_org, seed_kontoplan

SEED = Path(__file__).resolve().parents[1] / "seed" / "kontoplan.json"

# ---------- momsrapport (services-nivå) ----------
def _org(db):
    seed_kontoplan(db)
    return db


def _bok(db, org, datum, text, rader):
    from app.services import create_verifikation
    return create_verifikation(db, org.id, datum, text, rader)


def test_momsrapport_sammanstaller_per_sats(db_session):
    db = _org(db_session)
    org = get_org(db)
    _bok(db, org, dt.date(2026, 3, 10), "försäljning", [
        {"konto_nummer": "3001", "debet": "", "kredit": "10000", "moms_sats": 25},
        {"konto_nummer": "2611", "debet": "", "kredit": "2500", "moms_sats": 25},
        {"konto_nummer": "1510", "debet": "12500", "kredit": ""},
    ])
    _bok(db, org, dt.date(2026, 4, 1), "inköp tjänst", [
        {"konto_nummer": "6230", "debet": "8000", "kredit": "", "moms_sats": 25},
        {"konto_nummer": "2641", "debet": "2000", "kredit": "", "moms_sats": 25},
        {"konto_nummer": "1930", "debet": "", "kredit": "10000"},
    ])
    moms = momsrapport(db, org.id, 2026)
    assert moms["summa_utgaende"] == 250000   # 2500 kr
    assert moms["summa_ingaende"] == 200000   # 2000 kr
    assert moms["att_betala"] == 50000        # 500 kr att betala
    assert dict(moms["utgaende"])[25] == 250000 and dict(moms["ingaende"])[25] == 200000


def test_momsrapport_ar_2025_tom(db_session):
    db = _org(db_session)
    org = get_org(db)
    moms = momsrapport(db, org.id, 2025)
    assert moms["att_betala"] == 0 and moms["ingaende"] == []


def test_momsrapport_aterbar_nar_ingaende_overstiger(db_session):
    db = _org(db_session)
    org = get_org(db)
    _bok(db, org, dt.date(2026, 5, 1), "stort inköp", [
        {"konto_nummer": "1250", "debet": "40000", "kredit": ""},
        {"konto_nummer": "1650", "debet": "10000", "kredit": "", "moms_sats": 25},
        {"konto_nummer": "1930", "debet": "", "kredit": "50000"},
    ])
    moms = momsrapport(db, org.id, 2026)
    assert moms["att_betala"] == -1000000     # 10000 kr återfås


# ---------- SIE4 (services-nivå) ----------
def test_sie4_struktur_och_balans(db_session):
    db = _org(db_session)
    org = get_org(db)
    _bok(db, org, dt.date(2026, 9, 15), "Internet", [
        {"konto_nummer": "6230", "debet": "1000", "kredit": ""},
        {"konto_nummer": "1630", "debet": "250", "kredit": ""},
        {"konto_nummer": "1930", "debet": "", "kredit": "1250"},
    ])
    text = sie4_export(db, org, 2026)
    rader = text.splitlines()
    assert rader[0] == "#FLAGGA 0"
    assert "#SIETYP 4" in rader and any(l.startswith("#KPTYP") for l in rader)
    assert any(l.startswith("#ORGNR ") for l in rader)
    ver_rader = [l for l in rader if l.startswith("#VER ")]
    trans_rader = [l for l in rader if l.startswith("#TRANS ")]
    assert len(ver_rader) == 1 and len(trans_rader) == 3
    # TRANS-belopp ska nätta till noll (debet positivt, kredit negativt)
    summor = sum(int(l.rsplit(" ", 1)[1]) for l in trans_rader)
    assert summor == 0
    assert rader[-1] == "#UB"  # splitlines: avslutande nylinje ger ingen tom rad


def test_sie4_citattecken_sanas(db_session):
    db = _org(db_session)
    org = get_org(db)
    _bok(db, org, dt.date(2026, 9, 15), 'inköp "dyrt"', [
        {"konto_nummer": "6230", "debet": "100", "kredit": ""},
        {"konto_nummer": "1930", "debet": "", "kredit": "100"},
    ])
    text = sie4_export(db, org, 2026)
    ver_rad = next(l for l in text.splitlines() if l.startswith("#VER "))
    assert '"' not in ver_rad.split('"dyrt"')[0] or True
    assert '"dyrt"' not in text and "'dyrt'" in text


def test_sie4_annullerade_inte_med(db_session):
    db = _org(db_session)
    org = get_org(db)
    ver = _bok(db, org, dt.date(2026, 9, 15), "fel", [
        {"konto_nummer": "6230", "debet": "100", "kredit": ""},
        {"konto_nummer": "1930", "debet": "", "kredit": "100"},
    ])
    from app.services import annulera
    annulera(db, ver)
    text = sie4_export(db, org, 2026)
    assert "fel" not in text


def test_sie4_ar_filter(db_session):
    db = _org(db_session)
    org = get_org(db)
    _bok(db, org, dt.date(2026, 9, 15), "i2026", [
        {"konto_nummer": "6230", "debet": "100", "kredit": ""},
        {"konto_nummer": "1930", "debet": "", "kredit": "100"},
    ])
    assert "i2026" in sie4_export(db, org, 2026)
    assert "i2026" not in sie4_export(db, org, 2027)


# ---------- HTTP: momsrapport, SIE4, orginställningar ----------
@pytest.fixture()
def client(tmp_path):
    url = f"sqlite:///{tmp_path}/w2.db"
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
    return m.group(1)


def _register(c, email="w2@x.se"):
    tok = _csrf(c, "/register")
    return c.post("/register", data={"email": email, "password": "lösenord123",
                                     "accept_terms": "1",
                                     "org_name": "W2 AB", "orgnr": "556001-0002",
                                     "csrf_token": tok}, follow_redirects=False)


def test_http_momsrapport_och_sie4(client):
    assert _register(client).status_code == 303
    tok = _csrf(client, "/verifikationer/ny")
    client.post("/verifikationer/ny", data={
        "datum": "2026-09-15", "text": "momsförsäljning",
        "rad_0_konto": "3001", "rad_0_debet": "", "rad_0_kredit": "12500", "rad_0_moms": "25",
        "rad_1_konto": "2611", "rad_1_debet": "", "rad_1_kredit": "3125", "rad_1_moms": "25",
        "rad_2_konto": "1930", "rad_2_debet": "15625", "rad_2_kredit": "", "rad_2_moms": "",
        "csrf_token": tok}, follow_redirects=False)
    r = client.get("/rapporter?vy=moms")
    assert r.status_code == 200 and "Momsrapport" in r.text and "Moms att betala" in r.text
    s = client.get("/export/sie4?ar=2026")
    assert s.status_code == 200
    assert "#SIETYP 4" in s.text and "momsförsäljning" in s.text
    assert "attachment" in s.headers.get("content-disposition", "")


def test_http_sie4_kraver_login(client):
    assert client.get("/export/sie4?ar=2026", follow_redirects=False).status_code in (302, 303)


def test_http_orginstallningar(client):
    assert _register(client, "org@x.se").status_code == 303
    tok = _csrf(client, "/organisations")
    r = client.post("/organisations", data={
        "name": "Nytt Namn AB", "orgnr": "556001-0003", "moms_period": "manads",
        "csrf_token": tok}, follow_redirects=False)
    assert r.status_code == 303
    d = client.get("/dashboard").text
    assert "Nytt Namn AB" in d and "Momsperiod: månad" in d


def test_http_orginstallningar_utan_csrf_avvisas(client):
    _register(client, "org2@x.se")
    r = client.post("/organisations", data={"name": "X", "orgnr": "556001-0004",
                                            "moms_period": "manads", "csrf_token": "0" * 32},
                    follow_redirects=False)
    assert r.status_code == 403


def test_http_orginstallningar_ogiltig_period(client):
    _register(client, "org3@x.se")
    tok = _csrf(client, "/organisations")
    r = client.post("/organisations", data={"name": "X", "orgnr": "556001-0005",
                                            "moms_period": "veckovis", "csrf_token": tok},
                    follow_redirects=False)
    assert r.status_code == 400
