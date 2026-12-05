"""Bankimport: ICA csv + Handelsbanken xlsx -> staging-rader, dedupe, radering."""
import datetime as dt
import io

import pytest

from app import bankimport
from tests.helpers import get_org, seed_kontoplan


def _org(db):
    seed_kontoplan(db)
    return db


ICA_CSV = (
    "Datum;Text;Typ;Belopp;Saldo\n"
    "2026-09-01;ICA Maxi;Kortköp;-4,00 kr;3 075,52 kr\n"
    "2026-09-02;Lön;Insättning;25 000,00 kr;28 075,52 kr\n"
).encode()


def test_ica_csv_parse(db_session):
    rows = bankimport.parse_ica_csv(ICA_CSV)
    assert len(rows) == 2
    assert rows[0]["amount_ore"] == -400
    assert rows[0]["balance_ore"] == 307552
    assert rows[1]["amount_ore"] == 2500000
    assert rows[1]["text"] == "Lön (Insättning)"


def test_dedupe_och_import(db_session):
    db = _org(db_session)
    org = get_org(db)
    rows = bankimport.parse_ica_csv(ICA_CSV)
    s1 = bankimport.import_bank_rows(db, org.id, rows)
    assert s1 == {"importerade": 2, "dubbletter": 0, "total": 2}
    # samma fil igen: allt är dubbletter
    s2 = bankimport.import_bank_rows(db, org.id, rows)
    assert s2 == {"importerade": 0, "dubbletter": 2, "total": 2}
    # överlappande fil: en gammal + en ny rad
    overlap = bankimport.parse_ica_csv(ICA_CSV) + [{
        "source": "ica", "kontonamn": "ICA Matkonto",
        "trans_datum": dt.date(2026, 9, 3), "text": "Ny rad",
        "amount_ore": -100, "balance_ore": 306552,
    }]
    s3 = bankimport.import_bank_rows(db, org.id, overlap)
    assert s3 == {"importerade": 1, "dubbletter": 2, "total": 3}


def test_handelsbanken_xlsx_parse(db_session):
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Kontoutdrag", "1112 345 678", "Personkonto"])
    ws.append([None])
    ws.append(["Reskontradatum", "Transdatum", "Text", "Belopp", "Saldo"])
    ws.append([dt.date(2026, 9, 5), dt.date(2026, 9, 4), "Flytta pengar", -1500.0, 8300.0])
    buf = io.BytesIO()
    wb.save(buf)
    rows = bankimport.parse_handelsbanken_xlsx(buf.getvalue())
    assert len(rows) == 1
    assert rows[0]["kontonamn"] == "1112 345 678 Personkonto"
    assert rows[0]["trans_datum"] == dt.date(2026, 9, 4)
    assert rows[0]["amount_ore"] == -150000
    assert rows[0]["balance_ore"] == 830000


def test_detect_xlsx_via_magic(db_session):
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.Workbook()
    wb.active.append(["Reskontradatum", "Transdatum", "Text", "Belopp", "Saldo"])
    wb.active.append([dt.date(2026, 9, 5), dt.date(2026, 9, 5), "X", 10.0, 110.0])
    buf = io.BytesIO()
    wb.save(buf)
    rows = bankimport.detect_and_parse("kundtjanst.xlsx", buf.getvalue())
    assert len(rows) == 1 and rows[0]["source"] == "handelsbanken"


def test_okant_format_avvisas(db_session):
    with pytest.raises(ValueError, match="Okänt bankfilformat"):
        bankimport.detect_and_parse("random.csv", b"kolumn1;kolumn2\na;b\n")


def test_radera_bankrad(db_session):
    db = _org(db_session)
    org = get_org(db)
    rows = bankimport.parse_ica_csv(ICA_CSV)
    bankimport.import_bank_rows(db, org.id, rows)
    rader = bankimport.obokforda(db, org.id)
    assert len(rader) == 2
    db.delete(rader[0])
    db.commit()
    assert len(bankimport.obokforda(db, org.id)) == 1
