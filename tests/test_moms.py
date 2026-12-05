"""Week 2, feature 1: brutto-toggle + genererade momsrader (expand_moms)."""
import datetime as dt
import json
from pathlib import Path

import pytest

from app import models
from app.models import Konto
from app.services import ValidationError, create_verifikation, expand_moms

SEED = Path(__file__).resolve().parent.parent / "seed" / "kontoplan.json"


def seed(db):
    if db.query(Konto).count() == 0:
        for row in json.loads(SEED.read_text(encoding="utf-8")):
            db.add(Konto(nummer=row["nummer"], namn=row["namn"], klass=row["nummer"] // 1000,
                         grupp=row["nummer"] // 100, moms_sats=row.get("momssats")))
        db.commit()
    return db


def test_brutto_25_delas_i_netto_plus_moms(db_session):
    seed(db_session)
    rader = expand_moms(db_session, [
        {"konto_nummer": "1250", "debet": "15000", "kredit": "", "moms_sats": 25, "brutto": True},
        {"konto_nummer": "1910", "debet": "", "kredit": "15000", "moms_sats": None, "brutto": False},
    ])
    netto = next(r for r in rader if r["konto_nummer"] == "1250")
    assert netto["debet"] == 12000.0  # 15000 / 1.25
    assert netto.get("brutto") is False
    moms = next(r for r in rader if str(r["konto_nummer"]) == "2641")
    assert moms["debet"] == 3000 and moms.get("genererad") is True


def test_ingaende_moms_alltid_2641(db_session):
    """BAS: ingående moms på både varor och tjänster bokförs på 2641."""
    seed(db_session)
    varor = expand_moms(db_session, [
        {"konto_nummer": "4000", "debet": "1250", "kredit": "", "moms_sats": 25, "brutto": True},
        {"konto_nummer": "1930", "debet": "", "kredit": "1250", "brutto": False},
    ])
    assert any(str(r["konto_nummer"]) == "2641" for r in varor)
    tjanst = expand_moms(db_session, [
        {"konto_nummer": "6230", "debet": "250", "kredit": "", "moms_sats": 25, "brutto": True},
        {"konto_nummer": "1930", "debet": "", "kredit": "250", "brutto": False},
    ])
    assert any(str(r["konto_nummer"]) == "2641" for r in tjanst)


def test_intakt_med_brutto_far_utgaende_moms_2611(db_session):
    seed(db_session)
    rader = expand_moms(db_session, [
        {"konto_nummer": "3001", "debet": "", "kredit": "12500", "moms_sats": 25, "brutto": True},
        {"konto_nummer": "1930", "debet": "12500", "kredit": "", "brutto": False},
    ])
    assert any(str(r["konto_nummer"]) == "2611" and r.get("genererad") for r in rader)
    netto = next(r for r in rader if str(r["konto_nummer"]) == "3001")
    assert netto["kredit"] == 10000


def test_genererade_rader_balanserar_i_verifikation(db_session):
    seed(db_session)
    org = models.Organization(name="Test AB", orgnr="556000-0000")
    db_session.add(org)
    db_session.flush()
    rader = expand_moms(db_session, [
        {"konto_nummer": "1250", "debet": "14999.50", "kredit": "", "moms_sats": 25, "brutto": True},
        {"konto_nummer": "1910", "debet": "", "kredit": "14999.50", "brutto": False},
    ])
    ver = create_verifikation(db_session, org.id, dt.date(2026, 9, 15), "Dator kontant", rader)
    d = sum(r.debet_ore for r in ver.rader)
    k = sum(r.kredit_ore for r in ver.rader)
    assert d == k and d > 0  # balans på öre-nivå
    assert any(r.konto_nummer == 2641 for r in ver.rader)


def test_brutto_utan_moms_sats_avvisas(db_session):
    seed(db_session)
    with pytest.raises(ValidationError):
        expand_moms(db_session, [
            {"konto_nummer": "1250", "debet": "1000", "kredit": "", "moms_sats": None, "brutto": True},
        ])


def test_manuellt_lage_oforandrat(db_session):
    seed(db_session)
    rader = expand_moms(db_session, [
        {"konto_nummer": "6230", "debet": "1000", "kredit": "", "moms_sats": 25, "brutto": False},
        {"konto_nummer": "1630", "debet": "250", "kredit": "", "brutto": False},
        {"konto_nummer": "1930", "debet": "", "kredit": "1250", "brutto": False},
    ])
    assert len(rader) == 3 and not any(r.get("genererad") for r in rader)
