"""SIE4-import: parse + import + round-trip-orakel mot exportern."""
import datetime as dt

import pytest

from app import export as exporter
from app import sieimport
from app.services import ValidationError, konto_saldon
from tests.helpers import get_org, seed_kontoplan


def _org(db):
    seed_kontoplan(db)
    return db


def _bok(db, org, datum, text, rader):
    from app.services import create_verifikation
    return create_verifikation(db, org.id, datum, text, rader)


def _seed_two_years(db, org):
    _bok(db, org, dt.date(2026, 3, 10), "försäljning", [
        {"konto_nummer": "3001", "debet": "", "kredit": "10000"},
        {"konto_nummer": "1930", "debet": "10000", "kredit": ""},
    ])
    _bok(db, org, dt.date(2027, 2, 1), "kontor", [
        {"konto_nummer": "6212", "debet": "500", "kredit": ""},
        {"konto_nummer": "1930", "debet": "", "kredit": "500"},
    ])


def test_roundtrip_export_import_samma_saldon(db_session):
    db = _org(db_session)
    org = get_org(db)
    _seed_two_years(db, org)
    sie_text = exporter.render_sie4(exporter.collect(db, org.id))

    # ny org, importera
    org2 = type(org)(name="Importerad AB", orgnr="556000-1111")
    db.add(org2)
    db.commit()
    summary = sieimport.import_sie4(db, org2, sie_text)
    assert summary["importerade"] == 2 and summary["ib_skapat"] == 0

    # samma saldon i båda organisationer
    assert konto_saldon(db, org.id) == konto_saldon(db, org2.id)


def test_import_med_ib_skapar_ingaende_balans(db_session):
    db = _org(db_session)
    org = get_org(db)
    sie = "\n".join([
        "#FLAGGA 0", "#SIETYP 4", "#FORMAT PC8",
        "#FNAMN \"Gammalt AB\"", "#ORGNR 556000-2222",
        '#KONTO 1930 "Bank"', '#KONTO 2011 "Leverantörsskulder"',
        '#KONTO 2099 "Upplupna kostnader"', '#KONTO 2299 "Upplupna intäkter"',
        "#RAR -1 20260101 20261231",
        "#IB 1930 50000,00", "#IB 2011 -20000,00", "#IB 2099 -8000,00",
        '#VER B 1 20260201 "försäljning"',
        "#TRANS 3001 {} -5000,00", "#TRANS 1930 {} 5000,00",
    ]) + "\n"
    summary = sieimport.import_sie4(db, org, sie)
    # IB balanserar inte (50000 - 20000 - 8000 = 22000): hoppas över med varning
    assert summary["ib_skapat"] == 0
    assert any("balanserar inte" in w for w in summary["warnings"])
    # verifikationen importeras ändå
    assert summary["importerade"] == 1


def test_import_balanserad_ib_skapas(db_session):
    db = _org(db_session)
    org = get_org(db)
    sie = "\n".join([
        "#FLAGGA 0", "#SIETYP 4",
        '#KONTO 1930 "Bank"', '#KONTO 2011 "Skulder"',
        "#RAR -1 20260101 20261231",
        "#IB 1930 20000,00", "#IB 2011 -20000,00",
        '#VER "A" 1 20260301 "inköp"',
        "#TRANS 2011 {} -3000,00", "#TRANS 1930 {} 3000,00",
    ]) + "\n"
    summary = sieimport.import_sie4(db, org, sie)
    assert summary["ib_skapat"] == 1 and summary["warnings"] == []
    saldon = konto_saldon(db, org.id)
    assert saldon[1930] == 2300000 and saldon[2011] == -2300000


def test_obalanserad_ver_avvisas(db_session):
    db = _org(db_session)
    org = get_org(db)
    sie = "\n".join([
        "#SIETYP 4", '#KONTO 1930 "Bank"',
        "#RAR -1 20260101 20261231",
        '#VER B 1 20260310 "trasig"',
        "#TRANS 1930 {} 1000,00",
    ]) + "\n"
    with pytest.raises(ValueError, match="balanserar inte"):
        sieimport.parse_sie4(sie)


def test_sparrat_ar_blockerar_import(db_session):
    from app.services import sparra_ar
    db = _org(db_session)
    org = get_org(db)
    sparra_ar(db, org.id, 2026)
    sie = "\n".join([
        "#SIETYP 4", '#KONTO 1930 "Bank"', '#KONTO 3001 "Försäljning"',
        "#RAR -1 20260101 20261231",
        '#VER B 1 20260310 "försäljning"',
        "#TRANS 3001 {} -1000,00", "#TRANS 1930 {} 1000,00",
    ]) + "\n"
    with pytest.raises(ValidationError, match="spärrat"):
        sieimport.import_sie4(db, org, sie)


def test_okanda_konton_skapas_automatiskt(db_session):
    db = _org(db_session)
    org = get_org(db)
    sie = "\n".join([
        "#SIETYP 4", '#KONTO 9999 "Udda konto från annat system"',
        "#RAR -1 20260101 20261231",
        '#VER B 1 20260310 "kontering"',
        "#TRANS 9999 {} 1000,00", "#TRANS 1930 {} -1000,00",
    ]) + "\n"
    summary = sieimport.import_sie4(db, org, sie)
    assert summary["konton_skapade"] == 1 and summary["importerade"] == 1
    assert konto_saldon(db, org.id).get(9999) == 100000


def test_lopnummer_fortsatter_vid_krock(db_session):
    db = _org(db_session)
    org = get_org(db)
    _bok(db, org, dt.date(2026, 5, 1), "befintlig nr 1", [
        {"konto_nummer": "1930", "debet": "100", "kredit": ""},
        {"konto_nummer": "3001", "debet": "", "kredit": "100"},
    ])
    sie = "\n".join([
        "#SIETYP 4", '#KONTO 1930 "Bank"', '#KONTO 3001 "Försäljning"',
        "#RAR -1 20260101 20261231",
        '#VER B 1 20260310 "import med samma nr"',
        "#TRANS 3001 {} -2000,00", "#TRANS 1930 {} 2000,00",
    ]) + "\n"
    summary = sieimport.import_sie4(db, org, sie)
    assert summary["importerade"] == 1
    vers = db.query(__import__("app").models.Verifikation).filter_by(
        organization_id=org.id, year=2026).order_by("nummer").all()
    assert [v.nummer for v in vers] == [1, 2]  # inga krockar
