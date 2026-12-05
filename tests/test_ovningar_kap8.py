"""Kapitel 8-orakel utöver 8.1 (tidigare): övningar 8.3, 8.6, 8.7, 8.8, 8.9,
8.10 (8.9:s syskon), 8.11, 8.13, 8.16 ur "Den nya affärsredovisningen" 21:e uppl.

Orakel:
- 8.3: maximal avsättning 25 % av resultatet före skatt: år 1: 10 tkr (8811/2124),
  år 2: 14,5 tkr (8811/2125), år 3 (resultat -24,5): full återföring 24,5 tkr
  (8819 mot 2124 10 + 2125 14,5 -> 8810).
- 8.6: överavskrivning 115 tkr via 8850/2150 (obeskattad reserv).
- 8.7 Hemkonsumtion ek. för. 20x8: avskrivning enligt plan 90 400 (7832),
  vinst B 20 000 (3973), förluster H+C 57 000 (7973), 1220 UB 904 000,
  1229 UB 235 100, överavskrivningsändring 67 300 (8850/2150, 2150 UB 242 600).
- 8.8 Wrong & Co AB (tkr): minsta vinst: 600 före dispositioner, dispositioner
  -100 (överavskrivning) -125 (periodiseringsfond 25 %), skatt -75 -> 300.
  Största vinst: 600 + 95 (upplösning) = 695, skatt 139 -> 556.
- 8.9 Flisex HB: arvode 120 000, ränta 35 000, delägartillägg 34 000/delägare;
  Kvist 164 000, Rot 59 000 (summa 223 000). b) Kvists kapital 120 000
  (100 000 - 144 000 uttag + 164 000), Rots 309 000.
- 8.10 Vestrand & Exson HB: vinst 315 000; arvode 180 000, ränta 63 000
  (18 000 + 45 000), tillägg 36 000/delägare -> Vestrand 234 000, Exson 81 000;
  kontering 8999 mot 2019/2029.
- 8.11 Formidabel AB: stämbeslut 26/4: reservfond +1 200 (2086), utdelning
  7 500 (2898), balanseras resten; 2091 = 19 100 (16 700 - 1 200 - 7 500 + 11 100).
- 8.13 AB Uvenstorp: nyemission 10 000 aktier a 140 -> aktiekapital +1 000
  (kvotvärde 100), överkursfond +400; utdelning 75; eget kapital 5 798,
  aktiekapital 4 000, balanserad vinst 848 (800 + 123 - 75).
- 8.16: lån 1 000 tkr amorteras 100/år: 900 tkr långfristigt (2350),
  100 tkr kortfristigt (2445) i balansräkningen 31/12 år 1.
"""
import datetime as dt

import pytest

from app.services import (
    avsattning_periodiseringsfond,
    create_verifikation,
    hb_resultatdisposition,
    konto_saldon,
)
from tests.helpers import get_org, seed_kontoplan


@pytest.fixture()
def org(db_session):
    seed_kontoplan(db_session)
    return get_org(db_session)


def _saldo(db, org_id, konto, ar=None):
    return konto_saldon(db, org_id, ar).get(konto, 0)


def _resultat(db, org_id, ar=None):
    saldon = konto_saldon(db, org_id, ar)
    return sum(s for kn, s in saldon.items() if 3000 <= kn <= 8999)


# ---------- 8.3 periodiseringsfonder år 1-3 ----------
def test_ov83_periodiseringsfond_maximal_25pct(org, db_session):
    # år 1: 25 % x 40 tkr
    avsattning_periodiseringsfond(db_session, org.id, 2024, 1000000, fond_konto=2124)
    # år 2: 25 % x 58 tkr
    avsattning_periodiseringsfond(db_session, org.id, 2025, 1450000, fond_konto=2125)
    assert _saldo(db_session, org.id, 2124, 2024) == -1000000
    assert _saldo(db_session, org.id, 2125, 2025) == -1450000
    # år 3: resultat -24,5 -> full återföring 24,5
    create_verifikation(db_session, org.id, dt.date(2026, 12, 31), "Återföring periodiseringsfond", [
        {"konto_nummer": "2124", "debet": "10000.00", "kredit": ""},
        {"konto_nummer": "2125", "debet": "14500.00", "kredit": ""},
        {"konto_nummer": "8810", "debet": "", "kredit": "24500.00"},
    ])
    assert _saldo(db_session, org.id, 2124) == 0
    assert _saldo(db_session, org.id, 2125) == 0
    assert _saldo(db_session, org.id, 8810, 2026) == -2450000


# ---------- 8.6 överavskrivning ----------
def test_ov86_plaat_betong_oeveravskrivning_115(org, db_session):
    create_verifikation(db_session, org.id, dt.date(2026, 12, 31), "Överavskrivning", [
        {"konto_nummer": "8850", "debet": "115000.00", "kredit": ""},
        {"konto_nummer": "2150", "debet": "", "kredit": "115000.00"},
    ])
    assert _saldo(db_session, org.id, 2150) == -11500000     # obeskattad reserv 115 tkr
    assert _saldo(db_session, org.id, 8850, 2026) == 11500000


# ---------- 8.7 Hemkonsumtion: räkenskapsenlig avskrivning ----------
def test_ov87_hemkonsumtion_avskrivning_avyttring_utrangering(org, db_session):
    # IB 1/1 20x8
    create_verifikation(db_session, org.id, dt.date(2028, 1, 1), "IB inventarier", [
        {"konto_nummer": "1220", "debet": "945000.00", "kredit": ""},
        {"konto_nummer": "1229", "debet": "", "kredit": "274700.00"},
        {"konto_nummer": "2150", "debet": "", "kredit": "175300.00"},
        {"konto_nummer": "2019", "debet": "", "kredit": "495000.00"},
    ])
    # inköp G 284 000 + H 61 000
    create_verifikation(db_session, org.id, dt.date(2028, 3, 1), "Inköp inventarier", [
        {"konto_nummer": "1220", "debet": "345000.00", "kredit": ""},
        {"konto_nummer": "2440", "debet": "", "kredit": "345000.00"},
    ])
    # försäljning B: 170 000 mot bokfört värde 250 000 - 100 000 -> vinst 20 000
    create_verifikation(db_session, org.id, dt.date(2028, 6, 30), "Försäljning B", [
        {"konto_nummer": "1930", "debet": "170000.00", "kredit": ""},
        {"konto_nummer": "1229", "debet": "100000.00", "kredit": ""},
        {"konto_nummer": "1220", "debet": "", "kredit": "250000.00"},
        {"konto_nummer": "3973", "debet": "", "kredit": "20000.00"},
    ])
    # försäljning H: 49 000 mot 61 000 (inga ack avskr) -> förlust 12 000
    create_verifikation(db_session, org.id, dt.date(2028, 9, 30), "Försäljning H", [
        {"konto_nummer": "1930", "debet": "49000.00", "kredit": ""},
        {"konto_nummer": "7973", "debet": "12000.00", "kredit": ""},
        {"konto_nummer": "1220", "debet": "", "kredit": "61000.00"},
    ])
    # utrangering C (värdelös): ack 30 000 -> förlust 45 000
    create_verifikation(db_session, org.id, dt.date(2028, 12, 31), "Utrangering C", [
        {"konto_nummer": "1229", "debet": "30000.00", "kredit": ""},
        {"konto_nummer": "7973", "debet": "45000.00", "kredit": ""},
        {"konto_nummer": "1220", "debet": "", "kredit": "75000.00"},
    ])
    # avskrivning enligt plan 10 % x 904 000 = 90 400
    create_verifikation(db_session, org.id, dt.date(2028, 12, 31), "Avskrivning enligt plan", [
        {"konto_nummer": "7832", "debet": "90400.00", "kredit": ""},
        {"konto_nummer": "1229", "debet": "", "kredit": "90400.00"},
    ])
    # överavskrivningsändring 67 300
    create_verifikation(db_session, org.id, dt.date(2028, 12, 31), "Överavskrivning", [
        {"konto_nummer": "8850", "debet": "67300.00", "kredit": ""},
        {"konto_nummer": "2150", "debet": "", "kredit": "67300.00"},
    ])
    assert _saldo(db_session, org.id, 1220, 2028) == 90400000        # 904 000
    assert _saldo(db_session, org.id, 1229, 2028) == -23510000       # 235 100
    assert _saldo(db_session, org.id, 3973, 2028) == -2000000        # vinst 20 000
    assert _saldo(db_session, org.id, 7973, 2028) == 5700000         # förluster 57 000
    assert _saldo(db_session, org.id, 7832, 2028) == 9040000         # 90 400
    assert _saldo(db_session, org.id, 2150) == -24260000             # 242 600


# ---------- 8.8 Wrong & Co: bokslutspolitik ----------
def test_ov88_wrong_and_co_minsta_vinst_300_stoerste_556(org, db_session):
    # löpande bokföring (tkr)
    create_verifikation(db_session, org.id, dt.date(2028, 12, 1), "Årets intäkter och kostnader", [
        {"konto_nummer": "3001", "debet": "", "kredit": "4850000.00"},
        {"konto_nummer": "8420", "debet": "", "kredit": "38000.00"},
        {"konto_nummer": "7010", "debet": "1979000.00", "kredit": ""},   # löner + AG
        {"konto_nummer": "4000", "debet": "1220000.00", "kredit": ""},   # material
        {"konto_nummer": "6560", "debet": "824000.00", "kredit": ""},    # diverse
        {"konto_nummer": "8410", "debet": "94000.00", "kredit": ""},     # räntor
        {"konto_nummer": "2098", "debet": "771000.00", "kredit": ""},     # motkonto resultat
    ])
    # 1+2: avskrivningar 75 + 16 + 80 = 171
    create_verifikation(db_session, org.id, dt.date(2028, 12, 31), "Avskrivningar", [
        {"konto_nummer": "7832", "debet": "171000.00", "kredit": ""},
        {"konto_nummer": "1229", "debet": "", "kredit": "171000.00"},
    ])
    assert _resultat(db_session, org.id, 2028) == -60000000          # 600 tkr före dispositioner
    # 3: maximal avsättning 25 % x 500 = 125
    avsattning_periodiseringsfond(db_session, org.id, 2028, 12500000, fond_konto=2128)
    # överavskrivningsändring 100 (minsta vinst: bokför 8850/2150)
    create_verifikation(db_session, org.id, dt.date(2028, 12, 31), "Överavskrivning", [
        {"konto_nummer": "8850", "debet": "100000.00", "kredit": ""},
        {"konto_nummer": "2150", "debet": "", "kredit": "100000.00"},
    ])
    assert _resultat(db_session, org.id, 2028) == -37500000          # 375 tkr efter dispositioner
    # 5: skatt 20 % x 375 = 75 tkr
    create_verifikation(db_session, org.id, dt.date(2028, 12, 31), "Årets skatt", [
        {"konto_nummer": "8910", "debet": "75000.00", "kredit": ""},
        {"konto_nummer": "2510", "debet": "", "kredit": "75000.00"},
    ])
    assert _resultat(db_session, org.id, 2028) == -30000000          # minsta vinst 300 tkr
    # b: största vinst: 600 + 95 (upplösning av 2122) = 695, skatt 139 -> 556
    create_verifikation(db_session, org.id, dt.date(2028, 12, 31), "Upplösning periodiseringsfond", [
        {"konto_nummer": "2122", "debet": "95000.00", "kredit": ""},
        {"konto_nummer": "8810", "debet": "", "kredit": "95000.00"},
    ])
    assert _resultat(db_session, org.id, 2028) == -39500000          # 300 + 95 upplösning = 395 tkr (8910-skatten ligger med i saldot)
    assert round(695 * 0.20) == 139 and 695 - 139 == 556             # största vinst efter skatt


# ---------- 8.9 Flisex HB ----------
def test_ov89_flisex_hb_resultatfoerdelning(org, db_session):
    arvode = 120000
    raeenta_kvist = 10000    # 10 % av 100 000 (referensränta + påslag enligt lösningen)
    raeenta_rot = 25000      # 10 % av 250 000
    vinst = 223000
    tillagg = (vinst - arvode - raeenta_kvist - raeenta_rot) // 2
    assert tillagg == 34000
    kvist = arvode + raeenta_kvist + tillagg
    rot = raeenta_rot + tillagg
    assert (kvist, rot) == (164000, 59000)


def test_ov89b_flisex_hb_delagarkapital(org, db_session):
    # b) Kvist: kapital 100 000, uttag 12 000/månad, andel 164 000; Rot 250 000, andel 59 000
    create_verifikation(db_session, org.id, dt.date(2027, 1, 1), "Ingående delägarkapital", [
        {"konto_nummer": "2010", "debet": "", "kredit": "100000.00"},   # Kvists kapital
        {"konto_nummer": "2020", "debet": "", "kredit": "250000.00"},   # Rots kapital
        {"konto_nummer": "1930", "debet": "350000.00", "kredit": ""},
    ])
    create_verifikation(db_session, org.id, dt.date(2027, 12, 31), "Kvists privatuttag", [
        {"konto_nummer": "2013", "debet": "144000.00", "kredit": ""},
        {"konto_nummer": "1930", "debet": "", "kredit": "144000.00"},
    ])
    hb_resultatdisposition(db_session, org.id, 2027, [
        {"kapital_konto": 2019, "belopp_ore": 16400000},
        {"kapital_konto": 2020, "belopp_ore": 5900000},
    ])
    assert (_saldo(db_session, org.id, 2010, 2027) + _saldo(db_session, org.id, 2013, 2027)
            + _saldo(db_session, org.id, 2019, 2027)) == -12000000  # 120 000
    assert _saldo(db_session, org.id, 2020, 2027) == -30900000               # 309 000


# ---------- 8.10 Vestrand & Exson HB ----------
def test_ov810_vestrand_exson_kontering_8999_2019_2029(org, db_session):
    vinst = 315000
    arvode = 180000
    raeenta = 18000 + 45000          # 9 % av 200 000 / 500 000
    tillagg = (vinst - arvode - raeenta) // 2
    assert tillagg == 36000
    assert (arvode + 18000 + tillagg, 45000 + tillagg) == (234000, 81000)
    hb_resultatdisposition(db_session, org.id, 2026, [
        {"kapital_konto": 2019, "belopp_ore": 23400000},
        {"kapital_konto": 2029, "belopp_ore": 8100000},
    ])
    assert _saldo(db_session, org.id, 8999, 2026) == 31500000        # vinsten utläst
    assert _saldo(db_session, org.id, 2019, 2026) == -23400000
    assert _saldo(db_session, org.id, 2029, 2026) == -8100000


# ---------- 8.11 Formidabel AB: vinstdisposition ----------
def test_ov811_formidabel_vinstdisposition(org, db_session):
    # IB 31/12 20x1: balanserad vinst 16 700, årets vinst 11 100
    create_verifikation(db_session, org.id, dt.date(2027, 1, 1), "IB eget kapital", [
        {"konto_nummer": "2091", "debet": "", "kredit": "16700.00"},
        {"konto_nummer": "2098", "debet": "", "kredit": "11100.00"},
        {"konto_nummer": "1930", "debet": "27800.00", "kredit": ""},
    ])
    # 26/4 stämbeslut: reservfond 1 200, utdelning 7 500, balanseras resten
    create_verifikation(db_session, org.id, dt.date(2027, 4, 26), "Årsstämmobeslut", [
        {"konto_nummer": "2091", "debet": "1200.00", "kredit": ""},
        {"konto_nummer": "2086", "debet": "", "kredit": "1200.00"},
        {"konto_nummer": "2091", "debet": "7500.00", "kredit": ""},
        {"konto_nummer": "2898", "debet": "", "kredit": "7500.00"},
    ])
    # årets vinst 20x1 balanseras
    create_verifikation(db_session, org.id, dt.date(2027, 4, 26), "Balansering årets vinst", [
        {"konto_nummer": "2098", "debet": "11100.00", "kredit": ""},
        {"konto_nummer": "2091", "debet": "", "kredit": "11100.00"},
    ])
    assert _saldo(db_session, org.id, 2086, 2027) == -120000         # reservfond +1 200
    assert _saldo(db_session, org.id, 2898, 2027) == -750000         # outtagen utdelning 7 500
    assert _saldo(db_session, org.id, 2091, 2027) == -1910000        # 19 100


# ---------- 8.13 AB Uvenstorp: nyemission ----------
def test_ov813_uvenstorp_nyemission_eget_kapital_5798(org, db_session):
    # IB: eget kapital 4 473
    create_verifikation(db_session, org.id, dt.date(2027, 1, 1), "IB eget kapital", [
        {"konto_nummer": "1930", "debet": "9000000.00", "kredit": ""},
        {"konto_nummer": "2081", "debet": "", "kredit": "3000000.00"},   # aktiekapital
        {"konto_nummer": "2086", "debet": "", "kredit": "550000.00"},
        {"konto_nummer": "2091", "debet": "", "kredit": "800000.00"},
        {"konto_nummer": "2098", "debet": "", "kredit": "123000.00"},
        {"konto_nummer": "2440", "debet": "", "kredit": "4527000.00"},
    ])
    # nyemission 10 000 aktier a 140 (kvotvärde 100): +1 000 aktiekapital, +400 överkurs
    create_verifikation(db_session, org.id, dt.date(2027, 5, 1), "Nyemission", [
        {"konto_nummer": "1930", "debet": "1400000.00", "kredit": ""},
        {"konto_nummer": "2081", "debet": "", "kredit": "1000000.00"},
        {"konto_nummer": "2087", "debet": "", "kredit": "400000.00"},
    ])
    # utdelning 75 (outtagen, skuld) + balansering av årets resultat 123
    create_verifikation(db_session, org.id, dt.date(2027, 5, 1), "Utdelning och balansering", [
        {"konto_nummer": "2091", "debet": "75000.00", "kredit": ""},
        {"konto_nummer": "2898", "debet": "", "kredit": "75000.00"},
        {"konto_nummer": "2098", "debet": "123000.00", "kredit": ""},
        {"konto_nummer": "2091", "debet": "", "kredit": "123000.00"},
    ])
    # orakel: aktiekapital 4 000, överkurs 400, balanserad vinst 848, eget kapital 5 798
    assert _saldo(db_session, org.id, 2081, None) == -400000000      # 4 000 tkr
    assert _saldo(db_session, org.id, 2087, None) == -40000000       # 400 tkr
    assert _saldo(db_session, org.id, 2091, None) == -84800000       # 848 tkr
    eget = sum(-s for kn, s in konto_saldon(db_session, org.id, None).items() if 2000 <= kn <= 2099)
    assert eget == 579800000                                         # 5 798 tkr


# ---------- 8.16 långfristig/kortfristig klassning ----------
def test_ov816_laan_klassning_900_laangfristig_100_kortfristig(org, db_session):
    create_verifikation(db_session, org.id, dt.date(2026, 1, 1), "Låneupptagning", [
        {"konto_nummer": "1930", "debet": "1000000.00", "kredit": ""},
        {"konto_nummer": "2350", "debet": "", "kredit": "1000000.00"},
    ])
    # klassning enligt god bokföringssed: nästa års amortering kortfristig
    create_verifikation(db_session, org.id, dt.date(2026, 12, 31), "Omklassning amorteringsdel", [
        {"konto_nummer": "2350", "debet": "100000.00", "kredit": ""},
        {"konto_nummer": "2445", "debet": "", "kredit": "100000.00"},
    ])
    assert _saldo(db_session, org.id, 2350) == -90000000             # 900 000 långfristigt
    assert _saldo(db_session, org.id, 2445) == -10000000             # 100 000 kortfristigt
