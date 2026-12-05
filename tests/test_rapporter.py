"""Week 2: resultatrapport, balansrapport, kassaflöde, konto_saldon."""
import datetime as dt

from app.models import Konto, Organization
from app.services import balansrapport, kassaflode, konto_saldon, resultatrapport

SEED = __import__("pathlib").Path(__file__).resolve().parent.parent / "seed" / "kontoplan.json"


def seed(db, org):
    if db.query(Konto).count() == 0:
        for row in __import__("json").loads(SEED.read_text(encoding="utf-8")):
            db.add(Konto(nummer=row["nummer"], namn=row["namn"], klass=row["nummer"] // 1000,
                         grupp=row["nummer"] // 100, moms_sats=row.get("momssats")))
    db.commit()
    return db, org


def bok(db, org, datum, text, rader):
    from app.services import create_verifikation
    return create_verifikation(db, org.id, datum, text, rader)


def setup_org(db):
    org = db.query(Organization).first()
    if org is None:
        org = Organization(name="Test AB", orgnr="556000-0000")
        db.add(org)
        db.commit()
    return org


def test_konto_saldon_exkluderar_annullerade(db_session):
    db, org = seed(db_session, setup_org(db_session))
    ver = bok(db, org, dt.date(2026, 9, 15), "Internet", [
        {"konto_nummer": "6230", "debet": "1000", "kredit": ""},
        {"konto_nummer": "1630", "debet": "250", "kredit": ""},
        {"konto_nummer": "1930", "debet": "", "kredit": "1250"},
    ])
    saldon = konto_saldon(db, org.id)
    assert saldon[6230] == 100000 and saldon[1930] == -125000
    from app.services import annulera
    annulera(db, ver)
    assert konto_saldon(db, org.id) == {}


def test_resultatrapport_intakt_minus_kostnad(db_session):
    db, org = seed(db_session, setup_org(db_session))
    bok(db, org, dt.date(2026, 9, 15), "Faktura kund", [
        {"konto_nummer": "3001", "debet": "", "kredit": "10000"},
        {"konto_nummer": "2611", "debet": "2500", "kredit": ""},
        {"konto_nummer": "1510", "debet": "7500", "kredit": ""},
    ])
    bok(db, org, dt.date(2026, 9, 16), "Kontant internet", [
        {"konto_nummer": "6230", "debet": "800", "kredit": ""},
        {"konto_nummer": "1930", "debet": "", "kredit": "800"},
    ])
    res = resultatrapport(db, org.id)
    assert res["summa_intakter"] == 1000000   # 10000 kr
    assert res["summa_kostnader"] == 80000    # 800 kr
    assert res["resultat"] == 920000          # 9200 kr


def test_balansrapport_tillgangar_och_skulder(db_session):
    db, org = seed(db_session, setup_org(db_session))
    bok(db, org, dt.date(2026, 9, 15), "Kontant dator", [
        {"konto_nummer": "1250", "debet": "12000", "kredit": ""},
        {"konto_nummer": "1630", "debet": "3000", "kredit": ""},
        {"konto_nummer": "1930", "debet": "", "kredit": "15000"},
    ])
    bal = balansrapport(db, org.id)
    tillg = {kn: s for kn, _, s in bal["tillgangar"]}
    assert tillg[1250] == 1200000 and tillg[1630] == 300000 and tillg[1930] == -1500000
    assert bal["summa_tillgangar"] == 0       # balanserat verifikat: 15000 - 15000
    assert bal["skulder"] == []               # inga 2xxx-rader


def test_kassaflode_lopande_saldo(db_session):
    db, org = seed(db_session, setup_org(db_session))
    bok(db, org, dt.date(2026, 9, 1), "Insättning", [
        {"konto_nummer": "1930", "debet": "10000", "kredit": ""},
        {"konto_nummer": "2018", "debet": "", "kredit": "10000"},
    ])
    bok(db, org, dt.date(2026, 9, 15), "Internet", [
        {"konto_nummer": "6230", "debet": "800", "kredit": ""},
        {"konto_nummer": "1930", "debet": "", "kredit": "800"},
    ])
    rows, saldo = kassaflode(db, org.id)
    assert len(rows) == 2
    assert rows[0]["saldo"] == 1000000
    assert rows[1]["saldo"] == 920000
    assert saldo == 920000


def test_annullerad_kassa_rad_paverkar_inte_kassaflode(db_session):
    db, org = seed(db_session, setup_org(db_session))
    ver = bok(db, org, dt.date(2026, 9, 1), "Fel bokning", [
        {"konto_nummer": "1930", "debet": "5000", "kredit": ""},
        {"konto_nummer": "2018", "debet": "", "kredit": "5000"},
    ])
    from app.services import annulera
    annulera(db, ver)
    rows, saldo = kassaflode(db, org.id)
    assert rows == [] and saldo == 0
