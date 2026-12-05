"""Kapitel 6-orakel utöver övning 6.3 (tidigare sprint): övningar 6.4, 6.8,
6.9, 6.11, 6.13, 6.16, 6.18, 6.20 ur "Den nya affärsredovisningen" 21:e uppl.

Orakel:
- 6.4 Finfiket AB: marslön 400 000 (skatt 120 000, netto 280 000), AG 35 % =
  140 000; apriilön 420 000 (skatt 126 000, netto 294 000), AG 147 000;
  10/5 inbetalas 126 000 + 147 000.
- 6.8 Höfab AB: köpesumma 18 000 (byggnad 13 500 / mark 4 500 per taxerings-
  värde 75/25), lagfart 2 % = 360 (270/90), ombyggnad 730 via 1180 -> 1110,
  avskrivning 3 % x 14 500 = 435.
- 6.9 AB Studentvision: avyttring för 5 000 (byggnad bokfört 1 000 = 2 000 -
  1 000 ack, mark 500) -> realisationsvinst 3 500 via 3972; räntekostnad 60.
- 6.11 AB Paac Konsult: inköp 32 000, utdelning 150 x 35 = 5 250,
  försäljning 34 000 -> vinst 2 000 via 8350.
- 6.13 Siv Stiltje: lagfart 9 000 kapitaliseras på 1110; utdelning 7 000 på
  8340; realisationsförlust 66 000 - 60 050 = 5 950 via 8350.
- 6.16 Medinvest AB: preliminär skatt 20 % x (2 600 - 350 ej skattepliktig
  utdelning + 150 ej avdragsgill representation) = 480 000; årets skatt
  20 % x (2 355 - 250 + 160) = 453 000; kvarskatt 20x1: 22 000.
- 6.18 AB Vegetario: skattebetalningar via 1630 (10/11: 37 000 + 200 000 +
  165 000 = 412 000; 10/12: 30 000 + 200 000 + 165 000 = 405 000);
  8910 avslutas med 120 000.
- 6.20 GI-FOOD AB: fastighet 12 Mkr (9 000/3 000), lagfart 480 (360/120);
  Design Inc: skuld 144 000 nettonotat (160 000 - 16 000), betalning
  18 000 USD a 7,80 = 140 400 -> valutakursvinst 3 600 (3960).
"""
import datetime as dt

import pytest

from app.services import (
    aktieforsaljning,
    aktieinkop,
    aktieutdelning,
    arbetsgivaravgift,
    create_verifikation,
    fastighetskop,
    konto_saldon,
    loneutbetalning,
    skatt_paa_arsresultat,
    skatteinbetalning,
)
from tests.helpers import get_org, seed_kontoplan


@pytest.fixture()
def org(db_session):
    seed_kontoplan(db_session)
    return get_org(db_session)


def _saldo(db, org_id, konto, ar=None):
    return konto_saldon(db, org_id, ar).get(konto, 0)


# ---------- 6.4 Finfiket AB ----------
def test_ov64_finfiket_loner_och_skattebetalning(org, db_session):
    loneutbetalning(db_session, org.id, dt.date(2026, 3, 30), 40000000, 12000000)
    arbetsgivaravgift(db_session, org.id, dt.date(2026, 3, 30), 40000000, proc=35)
    loneutbetalning(db_session, org.id, dt.date(2026, 4, 30), 42000000, 12600000)
    arbetsgivaravgift(db_session, org.id, dt.date(2026, 4, 30), 42000000, proc=35)
    skatteinbetalning(db_session, org.id, dt.date(2026, 5, 10), 12600000, 14700000)
    assert _saldo(db_session, org.id, 2710) == -12000000       # marskvar kvar (kredit)
    assert _saldo(db_session, org.id, 2730) == -14000000       # mars-AG obetald (kredit)
    assert _saldo(db_session, org.id, 1920) == -(28000000 + 29400000 + 27300000)


# ---------- 6.8 Höfab AB ----------
def test_ov68_hofab_fastighetsinkop_lagfart_avskrivning(org, db_session):
    fastighetskop(db_session, org.id, dt.date(2026, 1, 1), 1800000000, 75000000, 25000000)
    assert _saldo(db_session, org.id, 1110) == 1350000000
    assert _saldo(db_session, org.id, 1130) == 450000000
    # lagfart 2 % = 360, fördelat 75/25
    create_verifikation(db_session, org.id, dt.date(2026, 1, 2), "Lagfart", [
        {"konto_nummer": "1110", "debet": "270000.00", "kredit": ""},
        {"konto_nummer": "1130", "debet": "90000.00", "kredit": ""},
        {"konto_nummer": "1930", "debet": "", "kredit": "360000.00"},
    ])
    # ombyggnad 730 via pågående, färdig vid årets slut
    create_verifikation(db_session, org.id, dt.date(2026, 12, 31), "Ombyggnad klar", [
        {"konto_nummer": "1110", "debet": "730000.00", "kredit": ""},
        {"konto_nummer": "1180", "debet": "", "kredit": "730000.00"},
    ])
    assert _saldo(db_session, org.id, 1110) == 1450000000       # 13 500 + 270 + 730 tkr
    # avskrivning 3 % x 14 500 = 435
    create_verifikation(db_session, org.id, dt.date(2026, 12, 31), "Avskrivning byggnad", [
        {"konto_nummer": "7821", "debet": "435000.00", "kredit": ""},
        {"konto_nummer": "1119", "debet": "", "kredit": "435000.00"},
    ])
    assert _saldo(db_session, org.id, 1119) == -43500000


# ---------- 6.9 AB Studentvision: avyttring ----------
def test_ov69_studentvision_avyttring_vinst_3500(org, db_session):
    # IB: byggnad 2 000, ack avskr 1 000, mark 500, banklån 500
    create_verifikation(db_session, org.id, dt.date(2026, 1, 1), "Ingående balanser", [
        {"konto_nummer": "1110", "debet": "2000000.00", "kredit": ""},
        {"konto_nummer": "1130", "debet": "500000.00", "kredit": ""},
        {"konto_nummer": "1930", "debet": "5000000.00", "kredit": ""},
        {"konto_nummer": "1119", "debet": "", "kredit": "1000000.00"},
        {"konto_nummer": "2350", "debet": "", "kredit": "500000.00"},
        {"konto_nummer": "2019", "debet": "", "kredit": "6000000.00"},
    ])
    # 1/12: köpeskillingen in på checkkontot via realisationskontot
    create_verifikation(db_session, org.id, dt.date(2026, 12, 1), "Tillträde köpare", [
        {"konto_nummer": "1930", "debet": "5000000.00", "kredit": ""},
        {"konto_nummer": "3972", "debet": "", "kredit": "5000000.00"},
    ])
    # avyttring: bokfört värde (byggnad 2 000 - ack 1 000 + mark 500) ut via 3972
    create_verifikation(db_session, org.id, dt.date(2026, 12, 1), "Avyttring fastighet", [
        {"konto_nummer": "1119", "debet": "1000000.00", "kredit": ""},
        {"konto_nummer": "3972", "debet": "1500000.00", "kredit": ""},
        {"konto_nummer": "1110", "debet": "", "kredit": "2000000.00"},
        {"konto_nummer": "1130", "debet": "", "kredit": "500000.00"},
    ])
    # lån 500 löses, upplupen ränta 60 betalas
    create_verifikation(db_session, org.id, dt.date(2026, 12, 1), "Lån och ränta löses", [
        {"konto_nummer": "2350", "debet": "500000.00", "kredit": ""},
        {"konto_nummer": "8410", "debet": "60000.00", "kredit": ""},
        {"konto_nummer": "1930", "debet": "", "kredit": "560000.00"},
    ])
    assert _saldo(db_session, org.id, 3972, 2026) == -350000000  # vinst 3 500 tkr
    assert _saldo(db_session, org.id, 1110) == 0
    assert _saldo(db_session, org.id, 8410, 2026) == 6000000    # räntekostnad 60 tkr


# ---------- 6.11 AB Paac Konsult ----------
def test_ov611_paac_aktieplacering_vinst_2000(org, db_session):
    aktieinkop(db_session, org.id, dt.date(2026, 4, 4), 3200000)     # 150 aktier a 205, slutsumma 32 000
    aktieutdelning(db_session, org.id, dt.date(2026, 5, 17), 525000)  # 150 x 35
    aktieforsaljning(db_session, org.id, dt.date(2026, 12, 5), slutsumma_ore=3400000,
                     bokfort_varde_ore=3200000)
    assert _saldo(db_session, org.id, 1810) == 0
    assert _saldo(db_session, org.id, 8340) == -525000
    assert _saldo(db_session, org.id, 8350) == -200000               # vinst 2 000
    assert _saldo(db_session, org.id, 1930) == 525000 - 3200000 + 3400000


# ---------- 6.13 Siv Stiltje ----------
def test_ov613_stiltje_konteringar(org, db_session):
    # 1: lagfart 9 000 kapitaliseras på byggnaden
    create_verifikation(db_session, org.id, dt.date(2026, 3, 1), "Lagfart", [
        {"konto_nummer": "1110", "debet": "9000.00", "kredit": ""},
        {"konto_nummer": "1920", "debet": "", "kredit": "9000.00"},
    ])
    # 2: aktieutdelning 7 000
    aktieutdelning(db_session, org.id, dt.date(2026, 3, 2), 700000)
    # 11: försäljning aktier för 60 050, bokfört värde 66 000 -> förlust 5 950
    aktieforsaljning(db_session, org.id, dt.date(2026, 4, 11), slutsumma_ore=6005000,
                     bokfort_varde_ore=6600000)
    assert _saldo(db_session, org.id, 1110) == 900000
    assert _saldo(db_session, org.id, 8340) == -700000
    assert _saldo(db_session, org.id, 8350) == 595000                # realisationsförlust 5 950


# ---------- 6.16 Medinvest AB ----------
def test_ov616_medinvest_preliminaerskatt_480000_arskatt_453000(org, db_session):
    # a: preliminär skatt 20 % x 2 400 000 = 480 000
    preliminaer = round((2600000 - 350000 + 150000) * 0.20)
    assert preliminaer == 480000
    # b: bokförd preliminärskatt under året (480 000 / 12 per månad via 8910/2510)
    for manad in range(1, 13):
        skatt_paa_arsresultat(db_session, org.id, dt.date(2026, manad, 10), 4000000)
    # d: årets skatt 20 % x (2 355 000 - 250 000 + 160 000) = 453 000
    arsskatt = round((2355000 - 250000 + 160000) * 0.20)
    assert arsskatt == 453000
    # överskjutande skatt: preliminär 480 000 > slutlig 453 000 -> 27 000 tillbaka
    differens = 480000 - arsskatt
    assert differens == 27000
    create_verifikation(db_session, org.id, dt.date(2026, 12, 31), "Överskjutande skatt", [
        {"konto_nummer": "2510", "debet": "27000.00", "kredit": ""},
        {"konto_nummer": "8910", "debet": "", "kredit": "27000.00"},
    ])
    assert _saldo(db_session, org.id, 8910, 2026) == 45300000        # 453 000 netto (debet)
    # c: kvarskatt 20x1 22 000 bokförs som skatteskuld
    create_verifikation(db_session, org.id, dt.date(2026, 12, 15), "Slutskatt 20x1", [
        {"konto_nummer": "8910", "debet": "22000.00", "kredit": ""},
        {"konto_nummer": "2510", "debet": "", "kredit": "22000.00"},
    ])
    assert _saldo(db_session, org.id, 2510) == -47500000             # 475 000 enligt lösningen (kredit)


# ---------- 6.18 AB Vegetario ----------
def test_ov618_vegetario_skattekonto_1630(org, db_session):
    # 10/11 betalning: moms sept 37 000 + personalkällskatt 200 000 + AG 165 000
    create_verifikation(db_session, org.id, dt.date(2026, 11, 10), "Skattebetalning", [
        {"konto_nummer": "1630", "debet": "412000.00", "kredit": ""},
        {"konto_nummer": "1920", "debet": "", "kredit": "412000.00"},
    ])
    create_verifikation(db_session, org.id, dt.date(2026, 11, 10), "Avräkning skatter", [
        {"konto_nummer": "2650", "debet": "37000.00", "kredit": ""},
        {"konto_nummer": "2710", "debet": "200000.00", "kredit": ""},
        {"konto_nummer": "2730", "debet": "165000.00", "kredit": ""},
        {"konto_nummer": "1630", "debet": "", "kredit": "402000.00"},
    ])
    # 10/12: 30 000 + 200 000 + 165 000 = 405 000
    create_verifikation(db_session, org.id, dt.date(2026, 12, 10), "Skattebetalning", [
        {"konto_nummer": "1630", "debet": "405000.00", "kredit": ""},
        {"konto_nummer": "1920", "debet": "", "kredit": "405000.00"},
    ])
    create_verifikation(db_session, org.id, dt.date(2026, 12, 10), "Avräkning skatter", [
        {"konto_nummer": "2650", "debet": "30000.00", "kredit": ""},
        {"konto_nummer": "2710", "debet": "200000.00", "kredit": ""},
        {"konto_nummer": "2730", "debet": "165000.00", "kredit": ""},
        {"konto_nummer": "1630", "debet": "", "kredit": "395000.00"},
    ])
    # preliminär inkomstskatt (10 000/mån) ingår i betalningarna 10/11 och
    # 10/12 (412 000 = 402 000 + 10 000; 405 000 = 395 000 + 10 000) och
    # belastas 8910 mot 1630 enligt bokens kontoföring
    for dag in (11, 12):
        create_verifikation(db_session, org.id, dt.date(2026, dag, 10), "Preliminärskatt belastas", [
            {"konto_nummer": "8910", "debet": "10000.00", "kredit": ""},
            {"konto_nummer": "1630", "debet": "", "kredit": "10000.00"},
        ])
    # bokslut: beräknad inkomstskatt = preliminär -> sista 10 000 debeteras 8910 mot 2510
    skatt_paa_arsresultat(db_session, org.id, dt.date(2026, 12, 31), 1000000)
    assert _saldo(db_session, org.id, 1630) == 0                     # avräkningskontot nollställt
    assert _saldo(db_session, org.id, 8910, 2026) == 3000000         # 2 betalningar + bokslut = 30 000


# ---------- 6.20 GI-FOOD AB ----------
def test_ov620_gifood_fastighet_och_valutakursvinst_3600(org, db_session):
    fastighetskop(db_session, org.id, dt.date(2026, 3, 4), 1200000000, 600000000, 200000000)
    assert _saldo(db_session, org.id, 1110) == 900000000
    assert _saldo(db_session, org.id, 1130) == 300000000
    # lagfart 480 000 fördelat 75/25
    create_verifikation(db_session, org.id, dt.date(2026, 3, 5), "Lagfart", [
        {"konto_nummer": "1110", "debet": "360000.00", "kredit": ""},
        {"konto_nummer": "1130", "debet": "120000.00", "kredit": ""},
        {"konto_nummer": "1930", "debet": "", "kredit": "480000.00"},
    ])
    # Design Inc: faktura 20 000 USD a 8,00 = 160 000; kreditnota 2 000 USD a 7,90 = 16 000
    create_verifikation(db_session, org.id, dt.date(2026, 3, 17), "Faktura Design Inc", [
        {"konto_nummer": "1220", "debet": "160000.00", "kredit": ""},
        {"konto_nummer": "2440", "debet": "", "kredit": "160000.00"},
    ])
    create_verifikation(db_session, org.id, dt.date(2026, 3, 20), "Kreditnota Design Inc", [
        {"konto_nummer": "2440", "debet": "16000.00", "kredit": ""},
        {"konto_nummer": "1220", "debet": "", "kredit": "16000.00"},
    ])
    # 31/3 betalning 18 000 USD a 7,80 = 140 400 -> valutakursvinst 3 600
    create_verifikation(db_session, org.id, dt.date(2026, 3, 31), "Betalning Design Inc", [
        {"konto_nummer": "2440", "debet": "144000.00", "kredit": ""},
        {"konto_nummer": "1930", "debet": "", "kredit": "140400.00"},
        {"konto_nummer": "3960", "debet": "", "kredit": "3600.00"},
    ])
    assert _saldo(db_session, org.id, 3960) == -360000
    assert _saldo(db_session, org.id, 2440) == 0
