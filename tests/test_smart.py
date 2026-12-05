"""Smart kontering v1: historik + kontonamnsmatchning, med källor."""
import datetime as dt

from app import smart
from tests.helpers import get_org, seed_kontoplan


def _org(db):
    seed_kontoplan(db)
    return db


def _bok(db, org, datum, text, rader):
    from app.services import create_verifikation
    return create_verifikation(db, org.id, datum, text, rader)


def test_historik_forslag_rangordnar(db_session):
    db = _org(db_session)
    org = get_org(db)
    for _ in range(3):
        _bok(db, org, dt.date(2026, 3, 10), "Telia internet", [
            {"konto_nummer": "6212", "debet": "300", "kredit": "", "moms_sats": 25},
            {"konto_nummer": "1930", "debet": "", "kredit": "300"},
        ])
    f = smart.forslag(db, org.id, "Telia internet räkning")
    assert f, "ska ge förslag"
    topp = f[0]
    assert topp["konto"] in (6212, 1930)
    assert any(k["konto"] == topp["konto"] and any(x.startswith("historik") for x in k["kallor"]) for k in f)
    # 6212 ska ha momsförslag 25 (dominerande mönster)
    s6212 = next((s for s in f if s["konto"] == 6212), None)
    if s6212:
        assert s6212["moms_sats"] == 25


def test_kontonamnsmatchning_utan_historik(db_session):
    db = _org(db_session)
    org = get_org(db)
    f = smart.forslag(db, org.id, "telefoni")
    assert any(s["konto"] == 6212 for s in f), "synonym/kontoplan-match ska ge 6212 Mobiltelefon"
    # BAS-namnen innehåller inte ordet "telefoni" på 6212, så förslaget kommer från
    # synonymtabellen i smart.py — källan ska framgå av förklaringen.
    kallor = " ".join(k for s in f if s["konto"] == 6212 for k in s["kallor"])
    assert "kontoplan" in kallor
    k = next(s for s in f if s["konto"] == 6212)
    assert any(x.startswith("kontoplan") for x in k["kallor"])


def test_inga_forslag_utan_text(db_session):
    db = _org(db_session)
    org = get_org(db)
    assert smart.forslag(db, org.id, "") == []
    assert smart.forslag(db, org.id, "   ") == []


def test_annullerade_raknas_inte(db_session):
    db = _org(db_session)
    org = get_org(db)
    v1 = _bok(db, org, dt.date(2026, 3, 10), "Telia internet", [
        {"konto_nummer": "6212", "debet": "300", "kredit": ""},
        {"konto_nummer": "1930", "debet": "", "kredit": "300"},
    ])
    from app.services import annulera
    annulera(db, v1)
    f = smart.forslag(db, org.id, "Telia internet")
    # bara kontoplan-match kvar; ingen historik-källa
    assert all(not any(x.startswith("historik") for x in s["kallor"]) for s in f)
