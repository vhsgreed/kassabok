"""Kapitel 7-orakel utöver 7.7/7.9a/7.10 (sprint 4): övningar 7.1, 7.9b,
7.12, 7.14, 7.16 ur "Den nya affärsredovisningen" 21:e uppl.

Orakel:
- 7.1 Östen Ärlig AB: 20x8 nedskrivs A (10 000) och B (4 000) med 100 %
  -> befarad förlust 14 000. 20x9: A betalar 10 000; B konstaterad förlust
  4 000 (6351); nedskrivningen återförs -> 6352 +14 000 i RR.
- 7.9b Skivimporten AB 20x5: MusikAB konkurs, utdelning 20 % = 8 000 ->
  konstaterad förlust 32 000 (6351); Ljudexperten värderas till noll ->
  ytterligare befarad förlust 2 000 (6352).
- 7.12 AB Cosmo (bokslut 20x4-12-31, CHF 1 = SEK 5,00):
  fordringar: 40 000 a 5,10 = 204 000 -> 200 000 (förlust 4 000);
  20 000 a 4,85 = 97 000 -> 100 000 (vinst 3 000).
  skulder: 30 000 a 5,20 = 156 000 -> 150 000 (vinst 6 000);
  10 000 a 4,90 = 49 000 -> 50 000 (förlust 1 000).
  1510 = 300 000, 2440 = 200 000, 3960 +9 000, 7960 -5 000.
- 7.14 Snabbostabil AB: inköp 152 000; utdelning 3 000; försäljning 500
  aktier för 82 000 mot anskaffningskostnad 76 000 -> vinst 6 000 (8350);
  kvarvarande 500 aktier NV 56 500 (500 x 115 - 1 000) mot 76 000 ->
  nedskrivning 19 500 (8370/1890).
- 7.16 AB Nickelproduktion: a) kortfristig placering 190 000, NV 175 000 ->
  nedskrivning 15 000 (8370/1890); b) andelar i koncernföretag 550 000,
  värde 450 000 -> varaktig värdeminskning 100 000 (8070/1318).
"""
import datetime as dt

import pytest

from app.services import (
    aktieforsaljning,
    aktieinkop,
    aktieutdelning,
    befarad_kundforlust,
    betalning_kund,
    create_verifikation,
    konstaterad_kundforlust,
    konto_saldon,
    valutauppjustering,
)
from tests.helpers import get_org, seed_kontoplan


@pytest.fixture()
def org(db_session):
    seed_kontoplan(db_session)
    return get_org(db_session)


def _saldo(db, org_id, konto, ar=None):
    return konto_saldon(db, org_id, ar).get(konto, 0)


# ---------- 7.1 Östen Ärlig AB ----------
def test_ov71_osten_arlig_aterforing_14000(org, db_session):
    # 20x8: båda fordringarna nedskrivna 100 %
    befarad_kundforlust(db_session, org.id, dt.date(2027, 12, 31), 1400000)
    assert _saldo(db_session, org.id, 6352, 2027) == 1400000
    assert _saldo(db_session, org.id, 1519, 2027) == -1400000
    # 20x9: A betalar hela sin skuld
    betalning_kund(db_session, org.id, dt.date(2028, 4, 5), 1000000)
    # B: konkurs avslutad utan utdelning -> konstaterad förlust 4 000
    konstaterad_kundforlust(db_session, org.id, dt.date(2028, 12, 31),
                            nominell_ore=400000, utdelning_ore=0)
    # återföring av 20x8 års nedskrivning
    create_verifikation(db_session, org.id, dt.date(2028, 12, 31), "Återföring nedskrivning", [
        {"konto_nummer": "1519", "debet": "14000.00", "kredit": ""},
        {"konto_nummer": "6352", "debet": "", "kredit": "14000.00"},
    ])
    assert _saldo(db_session, org.id, 6351, 2028) == 400000     # konstaterad förlust 4 000
    assert _saldo(db_session, org.id, 6352, 2028) == -1400000   # återföring +14 000 i RR
    assert _saldo(db_session, org.id, 1510) == -1400000        # 10 000 + 4 000 utlästa (ingen IB i testet)
    assert _saldo(db_session, org.id, 1519, None) == 0     # 2027-kredit och 2028-debet tar ut varandra


# ---------- 7.9b Skivimporten AB 20x5 ----------
def test_ov79b_skivimporten_konstaterad_32000_extra_befarad_2000(org, db_session):
    # IB 20x5: fordringar 40 000 + 20 000, nedskrivningar 16 000 + 18 000 (7.9a)
    create_verifikation(db_session, org.id, dt.date(2028, 1, 1), "Ingående balanser 20x5", [
        {"konto_nummer": "1510", "debet": "60000.00", "kredit": ""},
        {"konto_nummer": "1519", "debet": "", "kredit": "34000.00"},
        {"konto_nummer": "2019", "debet": "", "kredit": "26000.00"},
    ])
    # 1: MusikAB konkurs, slututdelning 20 % = 8 000 -> konstaterad förlust 32 000
    konstaterad_kundforlust(db_session, org.id, dt.date(2028, 10, 5),
                            nominell_ore=4000000, utdelning_ore=800000)
    # 2: Ljudexperten värderas till noll -> ytterligare befarad 2 000
    befarad_kundforlust(db_session, org.id, dt.date(2028, 12, 31), 200000)
    assert _saldo(db_session, org.id, 6351, 2028) == 3200000    # konstaterad 32 000
    assert _saldo(db_session, org.id, 6352, 2028) == 200000     # extra befarad 2 000
    assert _saldo(db_session, org.id, 1930) == 800000           # utdelning 8 000
    assert _saldo(db_session, org.id, 1510) == 2000000          # 20 000 kvar (Ljudexperten)


# ---------- 7.12 AB Cosmo: kursjusteringar vid bokslut ----------
def test_ov712_cosmo_kursjustering_3960_9000_7960_5000(org, db_session):
    # fordringar bokförda till fakturakurserna
    create_verifikation(db_session, org.id, dt.date(2026, 11, 17), "Faktura 1", [
        {"konto_nummer": "1510", "debet": "204000.00", "kredit": ""},
        {"konto_nummer": "3001", "debet": "", "kredit": "204000.00"},
    ])
    create_verifikation(db_session, org.id, dt.date(2026, 12, 5), "Faktura 2", [
        {"konto_nummer": "1510", "debet": "97000.00", "kredit": ""},
        {"konto_nummer": "3001", "debet": "", "kredit": "97000.00"},
    ])
    # skulder bokförda till fakturakurserna
    create_verifikation(db_session, org.id, dt.date(2026, 12, 10), "Faktura 3", [
        {"konto_nummer": "4000", "debet": "156000.00", "kredit": ""},
        {"konto_nummer": "2440", "debet": "", "kredit": "156000.00"},
    ])
    create_verifikation(db_session, org.id, dt.date(2026, 12, 18), "Faktura 4", [
        {"konto_nummer": "4000", "debet": "49000.00", "kredit": ""},
        {"konto_nummer": "2440", "debet": "", "kredit": "49000.00"},
    ])
    # bokslutskurs CHF 1 = SEK 5,00
    valutauppjustering(db_session, org.id, dt.date(2026, 12, 31), 1510, 20400000, 20000000)  # förlust 4 000
    valutauppjustering(db_session, org.id, dt.date(2026, 12, 31), 1510, 9700000, 10000000)   # vinst 3 000
    valutauppjustering(db_session, org.id, dt.date(2026, 12, 31), 2440, 15600000, 15000000, skuld=True)  # vinst 6 000
    valutauppjustering(db_session, org.id, dt.date(2026, 12, 31), 2440, 4900000, 5000000, skuld=True)    # förlust 1 000
    assert _saldo(db_session, org.id, 1510) == 30000000         # 300 000
    assert _saldo(db_session, org.id, 2440) == -20000000        # 200 000
    assert _saldo(db_session, org.id, 3960) == -900000          # vinst 9 000 kr
    assert _saldo(db_session, org.id, 7960) == 500000           # förlust 5 000 kr


# ---------- 7.14 Snabbostabil AB ----------
def test_ov714_snabbostabil_vinst_6000_nedskrivning_19500(org, db_session):
    aktieinkop(db_session, org.id, dt.date(2026, 2, 2), 15200000)       # 1 000 aktier, slutsumma
    aktieutdelning(db_session, org.id, dt.date(2026, 5, 10), 300000)    # 1 000 x 3
    # 6/8: säljnotans netto 82 000, anskaffningskostnad 500/1000 x 152 000 = 76 000
    aktieforsaljning(db_session, org.id, dt.date(2026, 8, 6),
                     slutsumma_ore=8200000, bokfort_varde_ore=7600000)
    # bokslut: 500 aktier, NV = 500 x 115 - 1 000 = 56 500 mot 76 000
    create_verifikation(db_session, org.id, dt.date(2026, 12, 31), "Nedskrivning kortfristig placering", [
        {"konto_nummer": "8370", "debet": "19500.00", "kredit": ""},
        {"konto_nummer": "1890", "debet": "", "kredit": "19500.00"},
    ])
    assert _saldo(db_session, org.id, 1810) == 7600000          # 76 000 kvar
    assert _saldo(db_session, org.id, 8340) == -300000          # utdelning 3 000
    assert _saldo(db_session, org.id, 8350) == -600000          # vinst 6 000
    assert _saldo(db_session, org.id, 8370, 2026) == 1950000    # nedskrivning 19 500
    assert _saldo(db_session, org.id, 1890, 2026) == -1950000


# ---------- 7.16 AB Nickelproduktion ----------
def test_ov716_nickelproduktion_nedskrivningar_15000_100000(org, db_session):
    aktieinkop(db_session, org.id, dt.date(2026, 6, 1), 19000000)       # a: 190 000, NV 175 000
    create_verifikation(db_session, org.id, dt.date(2026, 12, 31), "Nedskrivning kortfristig placering", [
        {"konto_nummer": "8370", "debet": "15000.00", "kredit": ""},
        {"konto_nummer": "1890", "debet": "", "kredit": "15000.00"},
    ])
    # b: koncernandlar 550 000, värde 450 000 -> varaktig värdeminskning 100 000
    create_verifikation(db_session, org.id, dt.date(2026, 1, 1), "IB koncernandlar", [
        {"konto_nummer": "1310", "debet": "550000.00", "kredit": ""},
        {"konto_nummer": "2019", "debet": "", "kredit": "550000.00"},
    ])
    create_verifikation(db_session, org.id, dt.date(2026, 12, 31), "Varaktig värdeminskning koncernandlar", [
        {"konto_nummer": "8070", "debet": "100000.00", "kredit": ""},
        {"konto_nummer": "1318", "debet": "", "kredit": "100000.00"},
    ])
    assert _saldo(db_session, org.id, 8370, 2026) == 1500000    # 15 000
    assert _saldo(db_session, org.id, 8070, 2026) == 10000000   # 100 000
    assert _saldo(db_session, org.id, 1890, 2026) == -1500000
    assert _saldo(db_session, org.id, 1318, 2026) == -10000000
