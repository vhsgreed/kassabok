"""Kontoöversikt (/konton) och kontohistorik (/konton/<nr>)."""
import re

import pytest
from fastapi.testclient import TestClient

from app.main import create_app, dk


def _csrf(text):
    return re.search(r'name="csrf_token" value="([0-9a-f]+)"', text).group(1)


@pytest.fixture()
def c():
    c = TestClient(create_app("sqlite://"), raise_server_exceptions=False)
    tok = _csrf(c.get("/register").text)
    c.post("/register", data={"accept_terms": "1", "email": "ko@x.se", "password": "hemligt123",
                              "org_name": "Konto AB", "csrf_token": tok})
    return c


def _boka(c, datum, text, rader):
    data = {"csrf_token": _csrf(c.get("/verifikationer/ny").text), "datum": datum, "text": text}
    for i, (konto, d, k) in enumerate(rader):
        data.update({f"rad_{i}_konto": konto, f"rad_{i}_debet": d, f"rad_{i}_kredit": k})
    r = c.post("/verifikationer/ny", data=data, follow_redirects=False)
    assert r.status_code == 303, r.text[:300]
    return r.headers["location"].rsplit("v", 1)[-1]


def test_dk_visar_aldrig_negativt():
    assert dk(125000) == "1 250,00 D"
    assert dk(-125000) == "1 250,00 K"
    assert dk(0) == "0,00"


def test_oversikt_listar_bara_bokforda_konton_med_dk_saldo(c):
    _boka(c, "2026-01-02", "Aktiekapital", [("1930", "25000", ""), ("2081", "", "25000")])
    html = c.get("/konton").text
    assert "1930" in html and "2081" in html
    assert "25 000,00 D" in html and "25 000,00 K" in html
    assert "-25 000" not in html
    assert "6212" not in html  # aldrig bokfört på


def test_upp_till_tre_rader_visas_i_listan_fler_kollapsas(c):
    for i in range(4):
        _boka(c, f"2026-02-0{i + 1}", f"Telefon {i}", [("6212", "100", ""), ("1930", "", "100")])
    _boka(c, "2026-03-01", "Kaffe unik", [("6071", "50", ""), ("1910", "", "50")])
    html = c.get("/konton").text
    # 6212 och 1930 har 4 bokningar -> endast sammanfattning + länk
    assert "Telefon 0" not in html and "4 bokningar" in html and "Visa hela historiken" in html
    # 6071 har 1 bokning -> raden visas direkt
    assert "Kaffe unik" in html
    # historiken visar allt, med löpande saldo
    h = c.get("/konton/6212").text
    assert all(f"Telefon {i}" in h for i in range(4))
    assert "400,00 D" in h and "100,00 D" in h


def test_arsfilter(c):
    _boka(c, "2025-12-31", "Förra året", [("6212", "100", ""), ("1930", "", "100")])
    _boka(c, "2026-01-01", "I år", [("6212", "200", ""), ("1930", "", "200")])
    assert "Förra året" not in c.get("/konton?ar=2026").text
    assert "300,00 D" in c.get("/konton").text


def test_okant_konto_ger_404(c):
    assert c.get("/konton/9876").status_code == 404


def test_annullering_syns_men_nollar_saldot(c):
    vid = _boka(c, "2026-04-01", "Felbokning", [("6212", "100", ""), ("1930", "", "100")])
    tok = _csrf(c.get(f"/verifikationer/{vid}").text)
    c.post(f"/verifikationer/{vid}/annullera", data={"csrf_token": tok})
    h = c.get("/konton/6212").text
    assert "Felbokning" in h and "Motverifikat" in h
    assert re.search(r"<tfoot>.*?0,00</td></tr></tfoot>", h, re.S)
    # motverifikationens detaljsida säger inte att den själv är annullerad
    mot = c.get(f"/verifikationer/{int(vid) + 1}").text
    assert "Denna verifikation annullerar" in mot and "Annullerad av" not in mot
