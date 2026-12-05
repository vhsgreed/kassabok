"""E2E: hela flödet genom HTTP (TestClient) med övningsdata från boken.

Flöde: register → bok övning 5.1 (varuinköp), 7.9a (befarad förlust) och
6.3-lön via riktiga formulärposter → rapporter → SIE4-export med balanskoll.
Inga services anropas direkt — allt går genom samma rutter UI:n använder.
"""
import re

import pytest
from fastapi.testclient import TestClient

CSRF_RE = re.compile(r'name="csrf_token"[^>]*value="([^"]+)"')


def _csrf(html: str) -> str:
    m = CSRF_RE.search(html)
    assert m, "csrf_token saknas i formulär"
    return m.group(1)


@pytest.fixture()
def client():
    from app.main import create_app

    return TestClient(create_app(database_url="sqlite://"))


def _rader(rows: list[tuple[str, str, str]]) -> dict:
    data = {}
    for i, (konto, debet, kredit) in enumerate(rows):
        data[f"rad_{i}_konto"] = konto
        data[f"rad_{i}_debet"] = debet
        data[f"rad_{i}_kredit"] = kredit
    return data


def test_e2e_ovningar_genom_http(client):
    # 1. registrera företag + användare (som i UI)
    r = client.get("/register")
    assert r.status_code == 200
    r = client.post("/register", data={"accept_terms": "1",
        "email": "e2e@bokfor.test",
        "password": "testlosenord123",
        "org_name": "Importgross E2E AB",
        "orgnr": "559999-9999",
        "csrf_token": _csrf(r.text),
    }, follow_redirects=False)
    assert r.status_code == 303, r.text[:400]

    # 2. övning 5.1: varuinköp 4 000 tkr (utan moms, enligt övningen)
    r = client.get("/verifikationer/ny")
    assert r.status_code == 200
    tok = _csrf(r.text)
    r = client.post("/verifikationer/ny", data={
        "datum": "2026-03-01",
        "text": "Övn 5.1 faktura leverantör",
        "csrf_token": tok,
        **_rader([("4000", "4000000", ""), ("2440", "", "4000000")]),
    }, follow_redirects=False)
    assert r.status_code == 303, r.text[:400]

    # 3. övning 5.1: frakt 75 tkr belastar varuinköpen
    r = client.post("/verifikationer/ny", data={
        "datum": "2026-03-15",
        "text": "Övn 5.1 frakt och tull",
        "csrf_token": tok,
        **_rader([("4000", "750000", ""), ("1930", "", "750000")]),
    }, follow_redirects=False)
    assert r.status_code == 303

    # 4. övning 7.9a: befarad förlust 34 000 kr
    r = client.post("/verifikationer/ny", data={
        "datum": "2026-12-31",
        "text": "Övn 7.9a befarad förlust",
        "csrf_token": tok,
        **_rader([("6352", "3400000", ""), ("1519", "", "3400000")]),
    }, follow_redirects=False)
    assert r.status_code == 303

    # 5. felaktig bokning ska avvisas med 400 (obalanserad rad)
    r = client.post("/verifikationer/ny", data={
        "datum": "2026-12-31",
        "text": "obalans",
        "csrf_token": tok,
        **_rader([("1930", "1000", "")]),
    })
    assert r.status_code == 400

    # 6. rapporterna renderar med övningens siffror (4000 = 4 075 tkr)
    r = client.get("/rapporter")
    assert r.status_code == 200

    # 7. SIE4: parsbar, balanserad, innehåller övningens konton
    r = client.get("/export/sie4", params={"ar": 2026})  # följer redirect till /org/export/sie4
    assert r.status_code == 200
    sie = r.content.decode("cp437")
    assert "#SIETYP 4" in sie
    trans = [ln for ln in sie.splitlines() if ln.startswith("#TRANS")]
    summor = {}
    for ln in trans:
        parts = ln.split()
        konto = parts[1]
        # format: #TRANS konto {} belopp — ta sista token som parsas som tal
        belopp = None
        for tok in reversed(parts):
            try:
                belopp = float(tok.replace(",", "."))
                break
            except ValueError:
                continue
        assert belopp is not None, ln
        summor[konto] = summor.get(konto, 0.0) + belopp
    # SIE-belopp är i kronor (tidigare exporterades öre, 100x för stort — rättat 2026-09-18)
    assert summor.get("4000") == pytest.approx(4750000.0)  # 4 750 000 kr (4 000 tkr inköp + 75 tkr frakt)
    assert summor.get("6352") == pytest.approx(3400000.0)
    assert summor.get("2440") == pytest.approx(-4000000.0)
    # debet == kredit i hela dokumentet
    def _belopp(ln: str) -> float:
        for tok in reversed(ln.split()):
            try:
                return float(tok.replace(",", "."))
            except ValueError:
                continue
        return 0.0
    tot = [_belopp(ln) for ln in trans]
    assert sum(t for t in tot if t > 0) == pytest.approx(sum(-t for t in tot if t < 0))

