"""Sprint 6 (kap 9): bokslutstablå + årsöverföring.

Orakel (bokens metod, kap 2 och 9):
- Resultatkontona 3xxx-8xxx nollställs av årsöverföringen, saldot går till
  eget kapital (2019); verifikationen dateras året efter så rapporterna förblir intakta.
- Bokslutstablån balanserar: summa tillgångar = eget kapital + obeskattade
  reserver + skulder (kap 9:s grundekvation).
"""
import datetime as dt

import pytest

from app.services import (
    arsavslut,
    bokslutstabla,
    create_verifikation,
    kassaflodesanalys,
)
from tests.helpers import get_org, seed_kontoplan
from tests.test_periodisering import _konto_saldo


@pytest.fixture()
def org(db_session):
    seed_kontoplan(db_session)
    return get_org(db_session)


def _basarg(org, db_session):
    """Mini-år: försäljning 100 000, inköp 40 000, hyra 20 000 → resultat 40 000 kr."""
    create_verifikation(db_session, org.id, dt.date(2026, 3, 1), "försäljning", [
        {"konto_nummer": "1930", "debet": "100000", "kredit": ""},
        {"konto_nummer": "3001", "debet": "", "kredit": "100000"},
    ])
    create_verifikation(db_session, org.id, dt.date(2026, 4, 1), "inköp", [
        {"konto_nummer": "4000", "debet": "40000", "kredit": ""},
        {"konto_nummer": "1930", "debet": "", "kredit": "40000"},
    ])
    create_verifikation(db_session, org.id, dt.date(2026, 5, 1), "hyra", [
        {"konto_nummer": "6210", "debet": "20000", "kredit": ""},
        {"konto_nummer": "1930", "debet": "", "kredit": "20000"},
    ])
    create_verifikation(db_session, org.id, dt.date(2026, 1, 1), "kapitalinsättning", [
        {"konto_nummer": "1930", "debet": "60000", "kredit": ""},
        {"konto_nummer": "2018", "debet": "", "kredit": "60000"},
    ])


def test_bokslutstabla_balanserar(org, db_session):
    _basarg(org, db_session)
    t = bokslutstabla(db_session, org.id, 2026)
    assert t["resultatrakning"]["resultat"] == 4000000          # 40 000 kr
    assert t["summa_tillgangar"] == t["summa_kapital_skulder"]
    assert t["balanserad"] is True
    assert t["eget_kapital"] == 6000000                          # kapitalkonton utan årets resultat
    assert t["summa_tillgangar"] == 10000000                     # bank 100 000


def test_arsavslut_nollstaller_resultatkonton_mot_kapital(org, db_session):
    _basarg(org, db_session)
    arsavslut(db_session, org.id, 2026)
    # resultatkontona tomma (saldon över alla år), kapitalkontot bär resultatet
    assert _konto_saldo(db_session, org.id, 3001) == 0
    assert _konto_saldo(db_session, org.id, 4000) == 0
    assert _konto_saldo(db_session, org.id, 6210) == 0
    # 2019 kredit -40 000 → nettoresultatet ligger i kapitalkontona
    assert _konto_saldo(db_session, org.id, 2019) == -4000000


def test_arsavslut_bevarar_arets_rapporter(org, db_session):
    """Årsöverföringen dateras nästa år 1/1: resultatrapport(ar) förblir intakt."""
    _basarg(org, db_session)
    arsavslut(db_session, org.id, 2026)
    from app.services import resultatrapport
    assert resultatrapport(db_session, org.id, 2026)["resultat"] == 4000000
    # året efter syns bara överföringsposterna (spegelvända rader), inga rörelser
    from app.services import konto_saldon
    s27 = konto_saldon(db_session, org.id, 2027)
    assert s27.get(3001) == 10000000 and s27.get(4000) == -4000000 and s27.get(6210) == -2000000


def test_arsavslut_dubbelbokning_balanserar(org, db_session):
    _basarg(org, db_session)
    ver = arsavslut(db_session, org.id, 2026)
    tot_debet = sum(r.debet_ore for r in ver.rader)
    tot_kredit = sum(r.kredit_ore for r in ver.rader)
    assert tot_debet == tot_kredit


def test_arsavslut_utan_resultat_kastar(org, db_session):
    with pytest.raises(Exception):
        arsavslut(db_session, org.id, 2026)


# ---------- kap 11: kassaflödesanalys (indirekt metod, mall övning 11.1) ----------
def _kredforsaljning_ar(org, db_session):
    """Kapital 60 k kontant; försäljning 100 k PÅ KREDIT; inköp 40 k + hyra 20 k kontant."""
    create_verifikation(db_session, org.id, dt.date(2026, 1, 1), "kapitalinsättning", [
        {"konto_nummer": "1930", "debet": "60000", "kredit": ""},
        {"konto_nummer": "2018", "debet": "", "kredit": "60000"},
    ])
    create_verifikation(db_session, org.id, dt.date(2026, 3, 1), "försäljning på kredit", [
        {"konto_nummer": "1510", "debet": "100000", "kredit": ""},
        {"konto_nummer": "3001", "debet": "", "kredit": "100000"},
    ])
    create_verifikation(db_session, org.id, dt.date(2026, 4, 1), "inköp", [
        {"konto_nummer": "4000", "debet": "40000", "kredit": ""},
        {"konto_nummer": "1930", "debet": "", "kredit": "40000"},
    ])
    create_verifikation(db_session, org.id, dt.date(2026, 5, 1), "hyra", [
        {"konto_nummer": "6210", "debet": "20000", "kredit": ""},
        {"konto_nummer": "1930", "debet": "", "kredit": "20000"},
    ])


def test_kassaflode_kontant_ar(org, db_session):
    """Allt kontant: rörelse +40 k, finansiering +60 k, total +100 k = Δbank."""
    _basarg(org, db_session)
    k = kassaflodesanalys(db_session, org.id, 2026)
    assert k["rorelse"]["kassaflode"] == 4000000
    assert k["investering"] == 0
    assert k["finansiering"]["kassaflode"] == 6000000
    assert k["arets_kassaflode"] == 10000000
    assert k["kontroll_ok"] is True


def test_kassaflode_kreditforsaljning_syns_i_fordringar(org, db_session):
    """Försäljning på kredit: resultat +40 k men fordran +100 k äter upp flödet.
    Rörelseflöde 40 k - 100 k = -60 k; finansiering +60 k; total 0 = Δbank."""
    _kredforsaljning_ar(org, db_session)
    k = kassaflodesanalys(db_session, org.id, 2026)
    assert k["rorelse"]["fore_forandring_rorelsekapital"] == 4000000
    assert k["rorelse"]["kundfordringar"] == -10000000
    assert k["rorelse"]["kassaflode"] == -6000000
    assert k["arets_kassaflode"] == 0
    assert k["kontroll_ok"] is True


def test_kassaflode_avskrivning_justeras_tillbaka(org, db_session):
    """Kapital 15 k, maskin 12 k kontant, avskrivning 3 k: rörelse 0 (kostnad + justering),
    investering -12 k, finansiering +15 k, total +3 k = Δbank."""
    _basarg(org, db_session)
    create_verifikation(db_session, org.id, dt.date(2026, 6, 1), "maskin", [
        {"konto_nummer": "1250", "debet": "12000", "kredit": ""},
        {"konto_nummer": "1930", "debet": "", "kredit": "12000"},
    ])
    create_verifikation(db_session, org.id, dt.date(2026, 12, 31), "avskrivning", [
        {"konto_nummer": "7832", "debet": "3000", "kredit": ""},
        {"konto_nummer": "1229", "debet": "", "kredit": "3000"},
    ])
    k = kassaflodesanalys(db_session, org.id, 2026)
    assert k["rorelse"]["avskrivningar"] == 300000
    assert k["rorelse"]["kassaflode"] == 4000000
    assert k["investering"] == -1200000
    assert k["finansiering"]["kassaflode"] == 6000000
    assert k["arets_kassaflode"] == 8800000
    assert k["likvida_delta"] == 8800000
    assert k["kontroll_ok"] is True
