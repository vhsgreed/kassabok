"""Tester för /nyckeltal-provet (app/nyckeltal.py + app/nyckeltal_extract.py).

OBS: tests/test_nyckeltal.py hör till en ANNAN funktion — kvot-nyckeltalen i
boken (app.services.nyckeltal). Dessa tester täcker gratisprovet: validering,
kö, kalkylblad, worker-loopen.

Worker-loopen testas med ett injicerat utdrag (monkeypatchad samla) så att
testerna inte rör nätverket; pars-lagret pinnas med ett syntetiskt iXBRL-dokument.
"""
import io
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select

from app import mail, models, nyckeltal, nyckeltal_extract
from app.db import Base, make_session_factory
from app.main import create_app


@pytest.fixture()
def client(tmp_path):
    app = create_app(f"sqlite:///{tmp_path}/test.db")
    with TestClient(app) as c:
        yield c


@pytest.fixture()
def db(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/test.db")
    Base.metadata.create_all(engine)
    s = make_session_factory(engine)()
    yield s
    s.close()


def _post(client, epost="prov@example.com", orgnr="5591056725", webbplats=""):
    r = client.get("/nyckeltal")
    tok = r.cookies.get("bokfor_pre_csrf")
    return client.post("/nyckeltal", data={
        "epost": epost, "orgnr": orgnr, "webbplats": webbplats, "csrf_token": tok,
    })


# ---------------------------------------------------------------- validering

def test_luhn():
    assert nyckeltal.luhn_ok("5591056725")
    assert nyckeltal.luhn_ok("5569018707")
    assert not nyckeltal.luhn_ok("5569018708")   # trasig kontrollsiffra
    assert not nyckeltal.luhn_ok("1234567890")
    assert not nyckeltal.luhn_ok("559105672")    # för kort
    assert not nyckeltal.luhn_ok("55910567250")  # för lång


def test_normalisera_blandat():
    giltiga, felaktiga = nyckeltal.normalisera_orgnr("559105-6725\n5569018707, 1234567890")
    assert giltiga == ["5591056725", "5569018707"]
    assert felaktiga == ["1234567890"]


def test_normalisera_dubblett_slas_ihop():
    giltiga, _ = nyckeltal.normalisera_orgnr("5591056725 559105-6725")
    assert giltiga == ["5591056725"]


# ---------------------------------------------------------------- formulär

def test_formular_hamtas(client):
    r = client.get("/nyckeltal")
    assert r.status_code == 200
    assert "Nyckeltal från Bolagsverket" in r.text
    assert "csrf_token" in r.text
    assert 'name="webbplats"' in r.text  # honungsfältet finns


def test_giltig_bestallning_koas(client, db):
    r = _post(client, orgnr="5591056725\n5569018707")
    assert r.status_code == 200
    assert "Tack" in r.text
    rader = list(db.scalars(select(models.NyckeltalRequest)))
    assert len(rader) == 1
    assert rader[0].status == "pending"
    assert rader[0].orgnr_json == "5591056725,5569018707"


def test_felaktigt_orgnr_avvisas(client, db):
    r = _post(client, orgnr="1234567890")
    assert r.status_code == 400
    assert "kontrollsiffra" in r.text
    assert list(db.scalars(select(models.NyckeltalRequest))) == []


def test_över_tak_avvisas(client, db):
    def giltigt_orgnr(i: int) -> str:
        bas = f"5591056{i:02d}"                    # 9 unika siffror + Luhn-siffra
        total = 0
        for k, c in enumerate(reversed(bas)):
            d = int(c)
            if k % 2 == 0:                         # kontrollsiffran "vägs" som udda steg
                d *= 2
                if d > 9:
                    d -= 9
            total += d
        return bas + str((10 - total % 10) % 10)

    orgnrs = "\n".join(giltigt_orgnr(i) for i in range(21))
    r = _post(client, orgnr=orgnrs)
    assert r.status_code == 400
    assert "Högst 20" in r.text
    assert list(db.scalars(select(models.NyckeltalRequest))) == []


def test_honungsfalt_latsas_lyckas(client, db):
    r = _post(client, webbplats="http://spam.example")
    assert r.status_code == 200
    assert "Tack" in r.text
    assert list(db.scalars(select(models.NyckeltalRequest))) == []


def test_tak_per_epost_per_dygn(client, db):
    assert _post(client).status_code == 200
    r = _post(client)
    assert r.status_code == 400
    assert "redan en beställning" in r.text
    assert len(list(db.scalars(select(models.NyckeltalRequest)))) == 1


def test_ogiltig_epost_avvisas(client, db):
    r = _post(client, epost="inte-en-epost")
    assert r.status_code == 400
    assert list(db.scalars(select(models.NyckeltalRequest))) == []


# ---------------------------------------------------------------- pars-lager

SYNTETISK = """
<html><head><title>5591056725 Test &amp; Prov AB - Årsredovisning</title></head><body>
<xbrli:context id="c1"><xbrli:period><xbrli:startdate>2025-01-01</xbrli:startdate>
<xbrli:enddate>2025-12-31</xbrli:enddate></xbrli:period></xbrli:context>
<xbrli:context id="c2"><xbrli:period><xbrli:instant>2025-12-31</xbrli:instant></xbrli:period></xbrli:context>
<ix:nonfraction name="se-gen-base:Nettoomsattning" contextRef="c1" unitRef="u1" scale="3">1 234</ix:nonfraction>
<ix:nonfraction name="se-gen-base:AretsResultat" contextRef="c1" unitRef="u1" scale="3" sign="-">56</ix:nonfraction>
<ix:nonfraction name="se-gen-base:Soliditet" contextRef="c2" unitRef="u1" scale="0">0,50</ix:nonfraction>
<ix:nonfraction name="se-gen-base:Aktiekapital" contextRef="c2" unitRef="u1" scale="3">50</ix:nonfraction>
</body></html>
"""


def test_parse_ixbrl_siffror_och_namn():
    p = nyckeltal_extract.parse_ixbrl(SYNTETISK)
    assert p["orgnr"] == "5591056725"
    assert p["name"] == "Test & Prov AB"          # HTML-entiteter avkodas
    s = p["series"]
    assert s["Nettoomsattning"]["2025-01-01/2025-12-31"] == 1234000.0
    assert s["AretsResultat"]["2025-01-01/2025-12-31"] == -56000.0     # sign="-"
    assert s["Soliditet"]["2025-12-31"] == 0.50                        # decimal-komma
    assert s["Aktiekapital"]["2025-12-31"] == 50000.0                  # scale=3


def test_parse_number_parentheses_och_skalning():
    assert nyckeltal_extract.parse_number("(1 234)", "3") == -1234000.0
    assert nyckeltal_extract.parse_number("879 743", "3") == 879743000.0
    assert nyckeltal_extract.parse_number("−5", "0") == -5.0


def test_rader_slar_ihop_instant_och_duration():
    p = nyckeltal_extract.parse_ixbrl(SYNTETISK)
    found = {"5591056725": [{"orgnr": "5591056725", "periodEnd": "2025-12-31",
                             "name": p["name"], "series": p["series"]}]}
    rows = nyckeltal_extract.rader(found)
    assert len(rows) == 1                      # EN rad per år, inte två
    row = rows[0]
    assert row["omsättning"] == 1234000.0
    assert row["årets resultat"] == -56000.0
    assert row["soliditet %"] == 50.0          # kvot -> procent
    assert row["aktiekapital"] == 50000.0


def test_bygg_xlsx_returnerar_riktig_fil():
    rows = [{"organisationsnummer": "5591056725", "företag": "Test AB",
             "räkenskapsår": "2025-12-31", "omsättning": 1000.0}]
    data = nyckeltal_extract.bygg_xlsx(rows, {"Källa": "test"})
    assert data[:2] == b"PK"                   # zip-baserad xlsx
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(data))
    assert wb["Nyckeltal"]["A2"].value == "5591056725"


# ---------------------------------------------------------------- worker

def _canned_found(orgnrs):
    return {o: [{"orgnr": o, "periodEnd": "2025-12-31", "name": "Test AB",
                 "series": {"Nettoomsattning": {"2025-01-01/2025-12-31": 1000000.0},
                            "AretsResultat": {"2025-01-01/2025-12-31": 100000.0},
                            "Soliditet": {"2025-12-31": 0.5}}}]
            for o in orgnrs}


def test_worker_skickar_och_markerar_klar(db, monkeypatch):
    mail.UTKORG.clear()
    b = nyckeltal.skapa_forfragan(db, "kund@example.com", ["5591056725"])
    monkeypatch.setattr(nyckeltal_extract, "samla",
                        lambda wanted, log=print: (_canned_found(wanted), ["batch1"]))
    utfall = nyckeltal.kor_en_omgang(db, log=lambda *a: None)
    assert utfall["skickade"] == 1 and utfall["fel"] == 0
    db.refresh(b)
    assert b.status == "done" and b.sent is not None
    assert len(mail.UTKORG) == 1
    assert mail.UTKORG[0]["bilaga"] == "nyckeltal.xlsx"
    assert mail.UTKORG[0]["bilaga_storlek"] > 0


def test_worker_skickar_aerligt_om_bolag_saknas(db, monkeypatch):
    """Ett bolag utan träff ska följa med som NOT FOUND, aldrig tyst försvinna."""
    mail.UTKORG.clear()
    nyckeltal.skapa_forfragan(db, "kund@example.com", ["5591056725", "5569018707"])
    monkeypatch.setattr(nyckeltal_extract, "samla",
                        lambda wanted, log=print: (_canned_found({"5591056725"}), ["batch1"]))
    utfall = nyckeltal.kor_en_omgang(db, log=lambda *a: None)
    assert utfall["skickade"] == 1
    assert "5569018707" in mail.UTKORG[0]["text"]   # nämns som utan träff


def test_worker_rensar_gamla_bestallningar(db):
    gammal = models.NyckeltalRequest(
        email="gammal@example.com", orgnr_json="5591056725", status="done",
        created=datetime.now(UTC) - timedelta(days=31))
    db.add(gammal)
    db.commit()
    bort = nyckeltal.rensa_gamla(db)
    assert bort == 1
    assert list(db.scalars(select(models.NyckeltalRequest))) == []


def test_worker_markera_fel_nar_brevet_avvisas(db, monkeypatch):
    """Aldrig 'done' när transporten nekade — tyst misslyckande är exakt felet
    som den här produkten finns till för att förhindra."""
    b = nyckeltal.skapa_forfragan(db, "kund@example.com", ["5591056725"])
    monkeypatch.setattr(nyckeltal_extract, "samla",
                        lambda wanted, log=print: (_canned_found(wanted), ["batch1"]))
    monkeypatch.setattr(mail, "skicka_med_bilaga", lambda *a, **k: False)
    utfall = nyckeltal.kor_en_omgang(db, log=lambda *a: None)
    assert utfall["fel"] == 1 and utfall["skickade"] == 0
    db.refresh(b)
    assert b.status == "error"
    assert "avvisades" in b.felmeddelande
