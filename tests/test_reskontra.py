"""Kund- och leverantörsreskontra: fakturor, (del)betalningar, åldersanalys, bankmatchning."""
import datetime as dt
import re

import pytest
from fastapi.testclient import TestClient

from app import models
from app.main import create_app
from app.services import (
    ValidationError,
    annulera,
    bankrad_matchningar,
    faktura_status,
    konto_saldon,
    registrera_betalning,
    registrera_faktura,
    reskontra_sammanfattning,
)
from tests.helpers import get_org, seed_kontoplan

D = dt.date


@pytest.fixture()
def org(db_session):
    seed_kontoplan(db_session)
    return get_org(db_session)


def _rader(ver):
    return {r.konto_nummer: (r.debet_ore, r.kredit_ore) for r in ver.rader}


def test_kundfaktura_kontering_och_nummerserie(org, db_session):
    f = registrera_faktura(db_session, org.id, "kund", "Kund AB", "", D(2026, 3, 1), D(2026, 3, 31), 3001, 1000000)
    assert f.fakturanummer == "1001" and f.total_ore == 1250000
    assert _rader(f.verifikation) == {1510: (1250000, 0), 3001: (0, 1000000), 2611: (0, 250000)}
    f2 = registrera_faktura(db_session, org.id, "kund", "Kund AB", "", D(2026, 3, 2), D(2026, 4, 1), 3001, 100, moms_sats=12)
    assert f2.fakturanummer == "1002" and _rader(f2.verifikation)[2621] == (0, 12)
    with pytest.raises(ValidationError):  # dubblett
        registrera_faktura(db_session, org.id, "kund", "X", "1001", D(2026, 3, 1), D(2026, 3, 31), 3001, 100)


def test_leverantorsfaktura_kontering(org, db_session):
    f = registrera_faktura(db_session, org.id, "leverantor", "Telia", "T-555", D(2026, 3, 1), D(2026, 3, 30), 6212, 80000)
    assert _rader(f.verifikation) == {6212: (80000, 0), 2641: (20000, 0), 2440: (0, 100000)}
    # samma nummer från annan leverantör är ok, från samma är dubblett
    registrera_faktura(db_session, org.id, "leverantor", "Tele2", "T-555", D(2026, 3, 1), D(2026, 3, 30), 6212, 100)
    with pytest.raises(ValidationError):
        registrera_faktura(db_session, org.id, "leverantor", "Telia", "T-555", D(2026, 3, 1), D(2026, 3, 30), 6212, 100)
    with pytest.raises(ValidationError):  # intäktskonto är fel för leverantörsfaktura
        registrera_faktura(db_session, org.id, "leverantor", "Y", "1", D(2026, 3, 1), D(2026, 3, 30), 3001, 100)


def test_delbetalning_och_status(org, db_session):
    f = registrera_faktura(db_session, org.id, "kund", "Kund AB", "", D(2026, 3, 1), D(2026, 3, 31), 3001, 1000000)
    assert faktura_status(f, D(2026, 3, 15))["status"] == "obetald"
    assert faktura_status(f, D(2026, 4, 10)) == {"status": "forfallen", "kvar": 1250000, "dagar_sen": 10}
    b = registrera_betalning(db_session, f, D(2026, 4, 12), 250000)
    assert _rader(b.verifikation) == {1930: (250000, 0), 1510: (0, 250000)}
    assert faktura_status(f, D(2026, 3, 15))["status"] == "delbetald"
    with pytest.raises(ValidationError):  # mer än återstår
        registrera_betalning(db_session, f, D(2026, 4, 13), 1000001)
    registrera_betalning(db_session, f, D(2026, 4, 13), 1000000)
    assert faktura_status(f)["status"] == "betald"
    assert konto_saldon(db_session, org.id).get(1510, 0) == 0
    with pytest.raises(ValidationError):
        registrera_betalning(db_session, f, D(2026, 4, 14), 1)


def test_annullerad_betalning_oppnar_fakturan_igen(org, db_session):
    f = registrera_faktura(db_session, org.id, "leverantor", "Telia", "9", D(2026, 3, 1), D(2026, 3, 30), 6212, 80000)
    b = registrera_betalning(db_session, f, D(2026, 3, 28), 100000)
    assert _rader(b.verifikation) == {2440: (100000, 0), 1930: (0, 100000)}
    annulera(db_session, b.verifikation)
    assert faktura_status(f, D(2026, 3, 29))["kvar"] == 100000
    annulera(db_session, f.verifikation)
    assert faktura_status(f)["status"] == "annullerad"


def test_aldersanalys_och_avstamning(org, db_session):
    registrera_faktura(db_session, org.id, "kund", "A", "", D(2026, 1, 1), D(2026, 1, 31), 3001, 100000)   # 125 000 öre
    registrera_faktura(db_session, org.id, "kund", "B", "", D(2026, 3, 1), D(2026, 3, 31), 3001, 200000)   # 250 000
    registrera_faktura(db_session, org.id, "kund", "C", "", D(2026, 4, 1), D(2026, 5, 31), 3001, 400000)   # 500 000
    s = reskontra_sammanfattning(db_session, org.id, "kund", D(2026, 4, 20))
    assert s["hinkar"] == {"ej_forfallet": 500000, "1_30": 250000, "31_60": 0, "over_60": 125000}
    assert s["oppet"] == 875000 and s["differens"] == 0
    # per ett tidigare datum räknas inte senare fakturor
    assert reskontra_sammanfattning(db_session, org.id, "kund", D(2026, 2, 1))["oppet"] == 125000


def test_bankrad_matchas_mot_faktura(org, db_session):
    f = registrera_faktura(db_session, org.id, "kund", "Kund AB", "", D(2026, 3, 1), D(2026, 3, 31), 3001, 1000000)
    lev = registrera_faktura(db_session, org.id, "leverantor", "Telia", "INV-7788", D(2026, 3, 1), D(2026, 3, 30), 6212, 80000)
    def rad(belopp, text):
        r = models.BankRad(organization_id=org.id, source="test", trans_datum=D(2026, 3, 20), text=text,
                           amount_ore=belopp, radhash=f"{belopp}{text}")
        db_session.add(r); db_session.commit()
        return r
    inbet = rad(1250000, "BG INBET 1001")
    assert bankrad_matchningar(db_session, org.id, inbet) == [f]
    utbet = rad(-100000, "TELIA INV-7788")
    assert bankrad_matchningar(db_session, org.id, utbet) == [lev]
    assert bankrad_matchningar(db_session, org.id, rad(-5, "okänt")) == []
    registrera_betalning(db_session, f, inbet.trans_datum, 1250000, bankrad=inbet)
    assert inbet.verifikation_id is not None and faktura_status(f)["status"] == "betald"


def _csrf(text):
    return re.search(r'name="csrf_token" value="([0-9a-f]+)"', text).group(1)


def test_reskontra_via_http():
    c = TestClient(create_app("sqlite://"), raise_server_exceptions=False)
    c.post("/register", data={"accept_terms": "1", "email": "r@x.se", "password": "hemligt123",
                              "org_name": "R AB", "csrf_token": _csrf(c.get("/register").text)})
    tok = _csrf(c.get("/reskontra/kund").text)
    r = c.post("/reskontra/kund", data={"csrf_token": tok, "motpart": "Kund AB", "fakturanummer": "",
                                        "fakturadatum": "2026-03-01", "forfallodatum": "2026-03-31",
                                        "konto": "3001", "netto": "10 000", "moms": "25", "text": "Konsult"})
    assert "Fakturan är bokförd" in r.text and "12 500,00" in r.text and "1001" in r.text
    fid = re.search(r"/reskontra/faktura/(\d+)", r.text).group(1)
    r = c.post(f"/reskontra/faktura/{fid}/betalning", data={"csrf_token": tok, "datum": "2026-03-20",
                                                           "belopp": "2500", "konto": "1930"})
    assert "Betalningen är bokförd" in r.text and "10 000,00" in r.text  # kvar
    r = c.post("/reskontra/leverantor", data={"csrf_token": tok, "motpart": "Telia", "fakturanummer": "",
                                              "fakturadatum": "2026-03-01", "forfallodatum": "2026-03-31",
                                              "konto": "6212", "netto": "100", "moms": "25"})
    assert r.status_code == 400 and "fakturanummer saknas" in r.text
