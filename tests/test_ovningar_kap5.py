"""Kapitel 5-orakel utöver övning 5.1 (sprint 3): övningar 5.3, 5.5, 5.7, 5.8,
5.9, 5.11, 5.14, 5.15, 5.18 ur "Den nya affärsredovisningen" 21:e uppl.
Övning 4.11-4.13 saknar läsbara lösningar i OCR (handskrift) - inga orakel.

Orakel:
- 5.3 AB Flyger: faktura 100 000 (80 000 + moms 20 000), kreditnota 37 500,
  kassarabatt 3 % på nettofakturan 62 500 = 1 875 (varor 1 500 på 3700 + moms
  375 på 2610/2611) -> inbetalning 60 625.
- 5.5 DATA EXPERTEN AB: ingående moms 25 000 - kreditnota 5 000, utgående 30 000
  -> att betala 10 000.
- 5.7 Julspecialisten AB: avdragsgill representation (280 + moms 70) ger ingående
  moms; april-moms 35 000 inbetalas via plusgiro.
- 5.8 Jan-Erik Vinter: frakt/försäkringsvillkor (fob/cif/fritt) styr om frakten
  belastar varuinköpet (4000), kundfordringen (1510) eller egen kostnad (5710).
- 5.9 Lager: IB 800, inköp 350+145+600, UB 850 -> kostnad sålda varor 1 045 tkr.
- 5.11 Epigon AB: USD 10 000 a 8,00 = 80 000; betalning a 7,50 = 75 000 ->
  valutakursvinst 5 000 (3960).
- 5.14 Postkläder AB: USD (19 000 a 7,20; kn 4 000 a 7,20; betalning 15 000 a
  7,70 = 115 500) -> förlust 7 500 (7960). GBP (12 000 a 11,10; kn 600 a 11,00;
  betalning 11 400 a 11,20 = 127 680) -> förlust 1 140. EUR-settlementens
  orakel är oläsligt i OCR (betalning 135 200 stämmer inte mot 142 800/10,40).
- 5.15 B. Jones Inc.: USD 16 000 a 7,20 = 115 200; betalning a 7,60 = 121 600 ->
  valutakursförlust 6 400 (7960).
- 5.18 Firma Klockimport: kassarabatt 22 000, betalning 1 127 000
  (196 000 CHF a 5,75), kursdifferens 49 000 (7960); upplupen ränta
  900 x 12 % x 3/12 = 27. Dröjsmålsräntan (tryckt "= 18,7") saknar
  reproducerbar formel i OCR - orakel saknas, inget test.
"""
import datetime as dt

import pytest

from app.services import (
    betalning_kund,
    betalning_leverantor,
    betalning_leverantor_valuta,
    create_verifikation,
    frakt_tull_inkop,
    konto_saldon,
    lager_avstamning,
    momsrapport,
    upplupen_kostnad,
    varuforsaljning,
    varuinkop,
)
from tests.helpers import get_org, seed_kontoplan


@pytest.fixture()
def org(db_session):
    seed_kontoplan(db_session)
    return get_org(db_session)


def _saldo(db, org_id, konto, ar=None):
    return konto_saldon(db, org_id, ar).get(konto, 0)


def _ver(db, org_id, datum, text, rader):
    return create_verifikation(db, org_id, datum, text, rader)


# ---------- 5.3 AB Flyger: kassarabatt vid kombinerad faktura/kreditnota ----------
def test_ov53_ab_flyger_kassarabatt_60625(org, db_session):
    varuforsaljning(db_session, org.id, dt.date(2026, 9, 10), 8000000)      # 80 000 + 20 000 moms
    varuforsaljning(db_session, org.id, dt.date(2026, 9, 14), 3000000,
                    kreditnota=True)                                        # -30 000 - 7 500 moms
    # 9/10 betalning med kassarabatt 3 %: 62 500 - 1 875 = 60 625
    _ver(db_session, org.id, dt.date(2026, 10, 9), "Betalning Vingur AB med kassarabatt", [
        {"konto_nummer": "1930", "debet": "60625.00", "kredit": ""},
        {"konto_nummer": "3700", "debet": "1500.00", "kredit": ""},     # intäktskorrigering (varor)
        {"konto_nummer": "2611", "debet": "375.00", "kredit": ""},      # momskorrigering
        {"konto_nummer": "1510", "debet": "", "kredit": "62500.00"},
    ])
    assert _saldo(db_session, org.id, 1930) == 6062500
    assert _saldo(db_session, org.id, 3700) == 150000
    assert _saldo(db_session, org.id, 1510) == 0


# ---------- 5.5 DATA EXPERTEN AB: momsflödet att betala 10 000 ----------
def test_ov55_dataexperten_moms_att_betala_10000(org, db_session):
    varuinkop(db_session, org.id, dt.date(2026, 1, 5), 10000000)            # 25 000 moms
    varuinkop(db_session, org.id, dt.date(2026, 1, 8), 2000000, kreditnota=True)  # -5 000 moms
    varuforsaljning(db_session, org.id, dt.date(2026, 1, 15), 12000000)     # 30 000 moms
    betalning_kund(db_session, org.id, dt.date(2026, 1, 23), 15000000)
    betalning_leverantor(db_session, org.id, dt.date(2026, 2, 3), 10000000)
    rep = momsrapport(db_session, org.id, 2026)
    assert rep["summa_ingaende"] == 2000000    # 20 000 kr (25 000 - 5 000)
    assert rep["summa_utgaende"] == 3000000    # 30 000 kr
    assert rep["att_betala"] == 1000000        # 10 000 kr
    _ver(db_session, org.id, dt.date(2026, 2, 24), "Inbetalning moms januari", [
        {"konto_nummer": "2650", "debet": "10000.00", "kredit": ""},
        {"konto_nummer": "1930", "debet": "", "kredit": "10000.00"},
    ])
    assert _saldo(db_session, org.id, 1930) == 15000000 - 10000000 - 1000000


# ---------- 5.7 Julspecialisten AB: representation + inbetald april-moms ----------
def test_ov57_julspecialisten_representation_och_momsinbetalning(org, db_session):
    # 9/6 kontant restaurangnota, avdragsgill: 280 + moms 70
    _ver(db_session, org.id, dt.date(2026, 6, 9), "Representation", [
        {"konto_nummer": "6071", "debet": "280.00", "kredit": ""},
        {"konto_nummer": "1650", "debet": "70.00", "kredit": "", "moms_sats": 25},
        {"konto_nummer": "1910", "debet": "", "kredit": "350.00"},
    ])
    assert _saldo(db_session, org.id, 1650) == 7000     # moms 70 kr avdragsgill
    assert _saldo(db_session, org.id, 6071) == 28000
    # 10/6 inbetalning av april-moms via plusgiro
    _ver(db_session, org.id, dt.date(2026, 6, 10), "Inbetalning moms april", [
        {"konto_nummer": "2650", "debet": "35000.00", "kredit": ""},
        {"konto_nummer": "1920", "debet": "", "kredit": "35000.00"},
    ])
    assert _saldo(db_session, org.id, 1920) == -3500000


# ---------- 5.8 Jan-Erik Vinter: fraktvillkor ----------
def test_ov58a_vinter_fob_kopare_betalar_frakt_till_varuinkop(org, db_session):
    varuinkop(db_session, org.id, dt.date(2026, 3, 1), 6000000, moms_sats=0)   # 60 000 utan moms
    frakt_tull_inkop(db_session, org.id, dt.date(2026, 3, 5), 500000)          # frakt 5 000 -> 4000
    frakt_tull_inkop(db_session, org.id, dt.date(2026, 3, 5), 35000)           # försäkring 350 -> 4000
    assert _saldo(db_session, org.id, 4000) == 6535000   # 60 000 + 5 000 + 350


def test_ov58b_vinter_fob_saljare_frakt_paa_kundfordringen(org, db_session):
    varuforsaljning(db_session, org.id, dt.date(2026, 3, 2), 1700000, moms_sats=0)
    _ver(db_session, org.id, dt.date(2026, 3, 2), "Frakt och försäkring fob Umeå", [
        {"konto_nummer": "1510", "debet": "2000.00", "kredit": ""},
        {"konto_nummer": "1910", "debet": "", "kredit": "2000.00"},
        {"konto_nummer": "1510", "debet": "100.00", "kredit": ""},
        {"konto_nummer": "1910", "debet": "", "kredit": "100.00"},
    ])
    assert _saldo(db_session, org.id, 1510) == 1910000   # 17 000 + 2 000 + 100


def test_ov58c_vinter_fritt_klient_fraekt_eget_kostnadskonto(org, db_session):
    varuforsaljning(db_session, org.id, dt.date(2026, 3, 3), 1200000, moms_sats=0)
    _ver(db_session, org.id, dt.date(2026, 3, 3), "Frakt fritt Hudiksvall", [
        {"konto_nummer": "5710", "debet": "500.00", "kredit": ""},
        {"konto_nummer": "1910", "debet": "", "kredit": "500.00"},
    ])
    assert _saldo(db_session, org.id, 5710) == 50000


def test_ov58d_vinter_faev_saeljare_betalor_inte_frakt(org, db_session):
    varuforsaljning(db_session, org.id, dt.date(2026, 3, 4), 900000, moms_sats=0)
    assert _saldo(db_session, org.id, 1510) == 900000    # 9 000, ingen fraktrad


# ---------- 5.9 lager: kostnad sålda varor 1 045 tkr ----------
def test_ov59_kostnad_sojda_varor_1045(org, db_session):
    _ver(db_session, org.id, dt.date(2026, 1, 1), "Ingående lager", [
        {"konto_nummer": "1410", "debet": "800000.00", "kredit": ""},
        {"konto_nummer": "2019", "debet": "", "kredit": "800000.00"},
    ])
    for belopp, manad, dag in [(35000000, 3, 15), (14500000, 5, 6), (60000000, 8, 2)]:
        varuinkop(db_session, org.id, dt.date(2026, manad, dag), belopp, moms_sats=0)
    lager_avstamning(db_session, org.id, 2026, 85000000)   # UB 850
    assert _saldo(db_session, org.id, 4000, 2026) == 104500000   # 1 095 + 800 - 850
    assert _saldo(db_session, org.id, 1410, 2026) == 85000000


# ---------- 5.11 Epigon AB: valutakursvinst 5 000 ----------
def test_ov511_epigon_valutakursvinst_5000(org, db_session):
    varuinkop(db_session, org.id, dt.date(2026, 5, 10), 8000000, moms_sats=0)  # USD 10 000 a 8,00
    frakt_tull_inkop(db_session, org.id, dt.date(2026, 5, 11), 240000)         # frakt 2 400
    _ver(db_session, org.id, dt.date(2026, 5, 14), "Moms vid införsel", [
        {"konto_nummer": "1650", "debet": "20000.00", "kredit": ""},
        {"konto_nummer": "1910", "debet": "", "kredit": "20000.00"},
    ])
    betalning_leverantor_valuta(db_session, org.id, dt.date(2026, 6, 8),
                                faktura_ore=8000000, betalning_ore=7500000)    # a 7,50
    assert _saldo(db_session, org.id, 3960) == -500000   # valutakursvinst 5 000
    assert _saldo(db_session, org.id, 2440) == 0


# ---------- 5.15 B. Jones Inc.: valutakursförlust 6 400 ----------
def test_ov515_jones_valutakursforlust_6400(org, db_session):
    varuinkop(db_session, org.id, dt.date(2026, 5, 10), 11520000, moms_sats=0)  # USD 16 000 a 7,20
    frakt_tull_inkop(db_session, org.id, dt.date(2026, 5, 11), 320000)
    _ver(db_session, org.id, dt.date(2026, 5, 14), "Moms vid införsel", [
        {"konto_nummer": "1650", "debet": "28800.00", "kredit": ""},
        {"konto_nummer": "1910", "debet": "", "kredit": "28800.00"},
    ])
    betalning_leverantor_valuta(db_session, org.id, dt.date(2026, 6, 8),
                                faktura_ore=11520000, betalning_ore=12160000)   # a 7,60
    assert _saldo(db_session, org.id, 7960) == 640000    # valutakursförlust 6 400
    assert _saldo(db_session, org.id, 2440) == 0


# ---------- 5.14 Postkläder AB: kursdifferenser USD/GBP ----------
def test_ov514_postklader_usd_kursforlust_7500(org, db_session):
    # 15/6 faktura USD 19 000 a 7,20 = 136 800 (moms vid införsel 34 200)
    _ver(db_session, org.id, dt.date(2026, 6, 15), "Faktura San Francisco", [
        {"konto_nummer": "4000", "debet": "136800.00", "kredit": ""},
        {"konto_nummer": "2440", "debet": "", "kredit": "136800.00"},
    ])
    # 6/7 kreditnota USD 4 000 a 7,20 = 28 800 (bokförd till fakturakursen)
    _ver(db_session, org.id, dt.date(2026, 7, 6), "Kreditnota San Francisco", [
        {"konto_nummer": "2440", "debet": "28800.00", "kredit": ""},
        {"konto_nummer": "4000", "debet": "", "kredit": "28800.00"},
    ])
    # 13/7 betalning USD 15 000 a 7,70 = 115 500 -> förlust 7 500
    betalning_leverantor_valuta(db_session, org.id, dt.date(2026, 7, 13),
                                faktura_ore=10800000, betalning_ore=11550000)
    assert _saldo(db_session, org.id, 7960) == 750000
    assert _saldo(db_session, org.id, 2440) == 0


def test_ov514_postklader_gbp_kursforlust_1140(org, db_session):
    # 14/7 faktura GBP 12 000 a 11,10 = 133 200 (EU-handel: 2645/2615 i boken)
    _ver(db_session, org.id, dt.date(2026, 7, 14), "Faktura Manchester", [
        {"konto_nummer": "4000", "debet": "133200.00", "kredit": ""},
        {"konto_nummer": "2440", "debet": "", "kredit": "133200.00"},
    ])
    # 5/8 kreditnota GBP 600 a 11,00 = 6 660
    _ver(db_session, org.id, dt.date(2026, 8, 5), "Kreditnota Manchester", [
        {"konto_nummer": "2440", "debet": "6660.00", "kredit": ""},
        {"konto_nummer": "4000", "debet": "", "kredit": "6660.00"},
    ])
    # 13/8 betalning GBP 11 400 a 11,20 = 127 680 -> förlust 1 140
    betalning_leverantor_valuta(db_session, org.id, dt.date(2026, 8, 13),
                                faktura_ore=12654000, betalning_ore=12768000)
    assert _saldo(db_session, org.id, 7960) == 114000
    assert _saldo(db_session, org.id, 2440) == 0


# ---------- 5.18 Firma Klockimport: delorakel ----------
def test_ov518_klockimport_kassarabatt_betalning_kursdifferens(org, db_session):
    # 2/6 inköp 1 000 klockor a CHF 200 a 5,50 = 1 100 000
    _ver(db_session, org.id, dt.date(2026, 6, 2), "Inköp klockor Schweiz", [
        {"konto_nummer": "4000", "debet": "1100000.00", "kredit": ""},
        {"konto_nummer": "2440", "debet": "", "kredit": "1100000.00"},
    ])
    # 5/6: (a) kassarabatt 22 000, (b) betalning 1 127 000, (c) kursdifferens 49 000
    _ver(db_session, org.id, dt.date(2026, 6, 5), "Betalning med kassarabatt och kursdifferens", [
        {"konto_nummer": "2440", "debet": "1100000.00", "kredit": ""},
        {"konto_nummer": "7960", "debet": "49000.00", "kredit": ""},
        {"konto_nummer": "1930", "debet": "", "kredit": "1127000.00"},
        {"konto_nummer": "3700", "debet": "", "kredit": "22000.00"},
    ])
    assert _saldo(db_session, org.id, 1930) == -112700000
    assert _saldo(db_session, org.id, 3700) == -2200000
    assert _saldo(db_session, org.id, 7960) == 4900000
    assert _saldo(db_session, org.id, 2440) == 0


def test_ov518_klockimport_upplupen_raenta_27(org, db_session):
    """Upplupen räntekostnad = 900 tkr x 12 % x 3/12 = 27 tkr (kap 3-service)."""
    upplupen_kostnad(db_session, org.id, dt.date(2026, 12, 31), 8410, 27000)
    assert _saldo(db_session, org.id, 2990, None) == -2700000
    assert _saldo(db_session, org.id, 8410, 2026) == 2700000
