"""Bokslut i UI:t: årets resultat mot eget kapital, låsning, ingående balanser."""
import datetime as dt
import re

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.services import (
    ValidationError,
    arets_resultat_ej_bokfort,
    balansrakning,
    bokfor_arets_resultat,
    create_verifikation,
    konto_historik,
    nyckeltal,
    resultatrapport,
    sparra_ar,
)
from tests.helpers import get_org, seed_kontoplan


@pytest.fixture()
def org(db_session):
    seed_kontoplan(db_session)
    return get_org(db_session)


def _bok(db, org, datum, rader, text="x"):
    return create_verifikation(db, org.id, datum, text, [
        {"konto_nummer": str(k), "debet": d, "kredit": c} for k, d, c in rader])


def _tva_ar(db, org):
    _bok(db, org, dt.date(2025, 1, 2), [(1930, "25000", ""), (2081, "", "25000")], "Aktiekapital")
    _bok(db, org, dt.date(2025, 6, 1), [(1930, "10000", ""), (3001, "", "10000")], "Sälj 2025")
    _bok(db, org, dt.date(2025, 7, 1), [(6212, "4000", ""), (1930, "", "4000")], "Tele 2025")
    _bok(db, org, dt.date(2026, 3, 1), [(1930, "3000", ""), (3001, "", "3000")], "Sälj 2026")


def test_balanser_fors_vidare_till_nasta_ar(org, db_session):
    _tva_ar(db_session, org)
    b = balansrakning(db_session, org.id, 2026)
    bank = next(r for g in b["tillgangar"] for r in g["rader"] if r["konto"] == 1930)
    assert (bank["ib"], bank["forandring"], bank["ub"]) == (3100000, 300000, 3400000)
    # 2025 har inget bokslut: vinsten 6 000 syns som "tidigare år, ej bokfört"
    assert b["ej_bokfort_tidigare"] == 600000 and b["ej_bokfort_arets"] == 300000
    assert b["balanserar"]


def test_bokfor_arets_resultat_och_las(org, db_session):
    _tva_ar(db_session, org)
    ver = bokfor_arets_resultat(db_session, org.id, 2025, 2098)
    assert ver.datum == dt.date(2025, 12, 31)
    rader = {r.konto_nummer: (r.debet_ore, r.kredit_ore) for r in ver.rader}
    assert rader == {8999: (600000, 0), 2098: (0, 600000)}
    # resultaträkningen påverkas inte, men allt är disponerat
    res = resultatrapport(db_session, org.id, 2025)
    assert res["resultat"] == 600000 and res["disponerat"] == 600000 and res["ej_bokfort"] == 0
    assert arets_resultat_ej_bokfort(db_session, org.id, 2025) == 0
    with pytest.raises(ValidationError):
        bokfor_arets_resultat(db_session, org.id, 2025, 2098)  # redan bokfört
    b = balansrakning(db_session, org.id, 2026)
    assert b["ej_bokfort_tidigare"] == 0 and b["balanserar"]
    ek = next(g for g in b["skulder"] if g["rubrik"] == "Eget kapital")
    assert ek["ib"] == 3100000  # 25 000 aktiekapital + 6 000 vinst
    # nyckeltal räknar inte vinsten två gånger
    assert nyckeltal(db_session, org.id, 2025)["soliditet"] == pytest.approx(1.0)
    sparra_ar(db_session, org.id, 2025)
    with pytest.raises(ValidationError):
        _bok(db_session, org, dt.date(2025, 12, 30), [(6212, "1", ""), (1930, "", "1")])


def test_forlust_bokfors_omvant(org, db_session):
    _bok(db_session, org, dt.date(2025, 5, 1), [(6212, "700", ""), (1930, "", "700")])
    ver = bokfor_arets_resultat(db_session, org.id, 2025, 2019)
    rader = {r.konto_nummer: (r.debet_ore, r.kredit_ore) for r in ver.rader}
    assert rader == {8999: (0, 70000), 2019: (70000, 0)}


def test_sen_rattelse_bokfor_mellanskillnaden(org, db_session):
    _tva_ar(db_session, org)
    bokfor_arets_resultat(db_session, org.id, 2025, 2098)
    _bok(db_session, org, dt.date(2025, 12, 20), [(6212, "1000", ""), (1930, "", "1000")])
    assert arets_resultat_ej_bokfort(db_session, org.id, 2025) == -100000
    v = bokfor_arets_resultat(db_session, org.id, 2025, 2098)
    assert {r.konto_nummer: (r.debet_ore, r.kredit_ore) for r in v.rader} == {8999: (0, 100000), 2098: (100000, 0)}
    assert arets_resultat_ej_bokfort(db_session, org.id, 2025) == 0


def test_kontohistorik_med_ar_startar_pa_ib(org, db_session):
    _tva_ar(db_session, org)
    h = konto_historik(db_session, org.id, 2026)
    assert h[1930]["ib"] == 3100000 and h[1930]["saldo"] == 3400000
    assert h[2081]["ib"] == -2500000 and h[2081]["rader"] == []  # IB men inga rörelser
    assert 3001 in h and h[3001]["ib"] is None  # resultatkonton har ingen IB


# ---------- HTTP ----------
def _csrf(text):
    return re.search(r'name="csrf_token" value="([0-9a-f]+)"', text).group(1)


def test_bokslutsflode_via_http():
    c = TestClient(create_app("sqlite://"), raise_server_exceptions=False)
    c.post("/register", data={"accept_terms": "1", "email": "b@x.se", "password": "hemligt123",
                              "org_name": "Bokslut AB", "csrf_token": _csrf(c.get("/register").text)})
    tok = _csrf(c.get("/verifikationer/ny").text)
    for datum, rader in [("2025-01-02", [("1930", "25000", ""), ("2081", "", "25000")]),
                         ("2025-06-01", [("1930", "10000", ""), ("3001", "", "10000")])]:
        data = {"csrf_token": tok, "datum": datum, "text": "t"}
        for i, (k, d, kr) in enumerate(rader):
            data.update({f"rad_{i}_konto": k, f"rad_{i}_debet": d, f"rad_{i}_kredit": kr})
        assert c.post("/verifikationer/ny", data=data, follow_redirects=False).status_code == 303
    page = c.get("/bokslut?ar=2025").text
    assert "Bokslut 2025" in page and "10 000,00" in page
    # låsning nekas innan resultatet är bokfört
    r = c.post("/bokslut/2025/las", data={"csrf_token": tok})
    assert "Bokför årets resultat innan" in r.text
    r = c.post("/bokslut/2025/resultat", data={"csrf_token": tok, "kapital_konto": "2098"})
    assert "Årets resultat är bokfört" in r.text
    r = c.post("/bokslut/2025/las", data={"csrf_token": tok})
    assert "Året är låst" in r.text
    # 2026 visar IB från 2025
    bal = c.get("/rapporter?vy=balans&ar=2026").text
    assert "35 000,00" in bal and "Balanserar" in bal
    r = c.post("/bokslut/2025/oppna", data={"csrf_token": tok})
    assert "öppnat igen" in r.text
