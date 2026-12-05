"""Sprint 2 (kap 10): nyckeltal — orakel från boken.

Formler (DNA s. 303-313):
- Kassalikviditet (s. 313, Game Invention AB): (25 229 - 5 361) / 12 856 = 1,55 ggr
- Soliditet (s. 309): eget kapital / totalt kapital
- Räntabilitet på eget kapital (s. 303): resultat efter finansiella poster / eget kapital
- Balanslikviditet (s. 312): omsättningstillgångar / kortfristiga skulder
"""
import datetime as dt

import pytest

from app.services import create_verifikation, nyckeltal
from tests.helpers import get_org, seed_kontoplan


@pytest.fixture()
def org(db_session):
    seed_kontoplan(db_session)
    return get_org(db_session)


def _kapitalinsattning(db, org, belopp):
    create_verifikation(db, org.id, dt.date(2026, 1, 2), "kapitalinsättning", [
        {"konto_nummer": "1930", "debet": str(belopp), "kredit": ""},
        {"konto_nummer": "2018", "debet": "", "kredit": str(belopp)},
    ])


def test_noll_data_ger_none_kvoter(org, db_session):
    k = nyckeltal(db_session, org.id, 2026)
    assert k["kassalikviditet"] is None
    assert k["soliditet"] is None
    assert k["rantabilitet_eget_kapital"] is None
    assert k["rorelsekapital"] == 0


def test_kassalikviditet_orakel_game_invention(org, db_session):
    """Rekonstruerar s. 313: OT 25 229 (varulager 5 361), kortfristiga skulder 12 856 → 1,55.

    I vår plan: 1410 varulager 5 361, 1930 bank 19 868, 2420 kortfristiga skulder 12 856,
    2018 eget kapital 12 373. Kapitalinsättning ingår redan i balansposten — ingen extra.
    """
    create_verifikation(db_session, org.id, dt.date(2026, 12, 31), "balanspost", [
        {"konto_nummer": "1410", "debet": "5361", "kredit": ""},   # varulager
        {"konto_nummer": "1930", "debet": "19868", "kredit": ""},  # bank
        {"konto_nummer": "2420", "debet": "", "kredit": "12856"},  # kortfristiga skulder
        {"konto_nummer": "2018", "debet": "", "kredit": "12373"},  # resterande eget kapital
    ])
    k = nyckeltal(db_session, org.id, 2026)
    # (19 868 + 5 361 - 5 361) / 12 856 = 1,545 ≈ 1,55 enligt boken (kassalikviditet exkl varulager)
    assert k["kassalikviditet"] == pytest.approx(1.545, abs=0.01)
    # balanslikviditet inkl varulager: 25 229 / 12 856 = 1,96
    assert k["balanslikviditet"] == pytest.approx(1.962, abs=0.01)


def test_soliditet_hela_finansiering_via_eget_kapital(org, db_session):
    _kapitalinsattning(db_session, org, 100000)
    k = nyckeltal(db_session, org.id, 2026)
    assert k["soliditet"] == pytest.approx(1.0)
    assert k["detaljer"]["eget_kapital"] == 10000000


def test_soliditet_halv_finansierad(org, db_session):
    _kapitalinsattning(db_session, org, 50000)
    create_verifikation(db_session, org.id, dt.date(2026, 3, 1), "banklån", [
        {"konto_nummer": "1930", "debet": "50000", "kredit": ""},
        {"konto_nummer": "2350", "debet": "", "kredit": "50000"},
    ])
    k = nyckeltal(db_session, org.id, 2026)
    assert k["soliditet"] == pytest.approx(0.5)


def test_rantabilitet_eget_kapital(org, db_session):
    """100 000 insatt, 10 000 vinst → räntabilitet 10 % (före skatt, s. 303)."""
    _kapitalinsattning(db_session, org, 100000)
    create_verifikation(db_session, org.id, dt.date(2026, 6, 1), "tjänsteförsäljning", [
        {"konto_nummer": "1930", "debet": "110000", "kredit": ""},
        {"konto_nummer": "3001", "debet": "", "kredit": "110000"},
    ])
    create_verifikation(db_session, org.id, dt.date(2026, 6, 2), "kostnader", [
        {"konto_nummer": "5310", "debet": "100000", "kredit": ""},
        {"konto_nummer": "1930", "debet": "", "kredit": "100000"},
    ])
    k = nyckeltal(db_session, org.id, 2026)
    assert k["rantabilitet_eget_kapital"] == pytest.approx(0.1)
    assert k["detaljer"]["resultat"] == 1000000  # 10 000 kr


def test_förlust_reducerar_eget_kapital(org, db_session):
    """Förlust betald ur banken sänker både tillgångar och kapital → soliditeten
    hålls kvar om inga skulder tillkommer (tiding 50 000 insatt, 10 000 förlust).
    """
    _kapitalinsattning(db_session, org, 50000)
    create_verifikation(db_session, org.id, dt.date(2026, 6, 2), "kostnad utan intäkt", [
        {"konto_nummer": "5310", "debet": "10000", "kredit": ""},
        {"konto_nummer": "1930", "debet": "", "kredit": "10000"},
    ])
    k = nyckeltal(db_session, org.id, 2026)
    assert k["soliditet"] == pytest.approx(40000 / 40000)   # tillgång 40 k, kapital 40 k
    assert k["detaljer"]["resultat"] == -1000000


def test_förlust_med_skulder_sänker_soliditet(org, db_session):
    """50 000 insatt + 50 000 banklån; 10 000 förlust → 40/90 ≈ 0,444."""
    _kapitalinsattning(db_session, org, 50000)
    create_verifikation(db_session, org.id, dt.date(2026, 3, 1), "banklån", [
        {"konto_nummer": "1930", "debet": "50000", "kredit": ""},
        {"konto_nummer": "2350", "debet": "", "kredit": "50000"},
    ])
    create_verifikation(db_session, org.id, dt.date(2026, 6, 2), "kostnad utan intäkt", [
        {"konto_nummer": "5310", "debet": "10000", "kredit": ""},
        {"konto_nummer": "1930", "debet": "", "kredit": "10000"},
    ])
    k = nyckeltal(db_session, org.id, 2026)
    assert k["soliditet"] == pytest.approx(40000 / 90000, abs=0.001)


def test_ar_filter_2027_inte_2026(org, db_session):
    _kapitalinsattning(db_session, org, 100000)
    k2026 = nyckeltal(db_session, org.id, 2026)
    assert k2026["soliditet"] == pytest.approx(1.0)
    k2027 = nyckeltal(db_session, org.id, 2027)
    # balanskonton förs vidare mellan åren (ändrat 2026-09-19): kapitalet från
    # 2026 finns kvar 2027 även utan nya verifikationer
    assert k2027["soliditet"] == pytest.approx(1.0)
    assert nyckeltal(db_session, org.id, 2025)["soliditet"] is None  # före första bokningen
    # utan filter summeras alla år
    kalla = nyckeltal(db_session, org.id)
    assert kalla["soliditet"] == pytest.approx(1.0)


def test_langfristigt_banklan_ingar_ej_i_kassalikviditet(org, db_session):
    """BAS grupp 22 = långfristiga skulder (2350 Banklån): ska inte sänka kassalikviditet.

    100 000 insatt + 80 000 banklån (→ bank 180 000) + 20 000 kortfristig skuld:
    kassalikviditet = 180 000 / 20 000 = 9,0 — INTE 180 000/100 000 = 1,8.
    """
    _kapitalinsattning(db_session, org, 100000)
    create_verifikation(db_session, org.id, dt.date(2026, 3, 1), "banklån", [
        {"konto_nummer": "1930", "debet": "80000", "kredit": ""},
        {"konto_nummer": "2350", "debet": "", "kredit": "80000"},
    ])
    create_verifikation(db_session, org.id, dt.date(2026, 4, 1), "skuld till leverantör", [
        {"konto_nummer": "4000", "debet": "20000", "kredit": ""},
        {"konto_nummer": "2440", "debet": "", "kredit": "20000"},
    ])
    k = nyckeltal(db_session, org.id, 2026)
    assert k["kassalikviditet"] == pytest.approx(9.0)
    assert k["detaljer"]["langfristiga_skulder"] == 8000000
    assert k["detaljer"]["kortfristiga_skulder"] == 2000000
