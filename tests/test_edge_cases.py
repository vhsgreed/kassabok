"""Edge-case-svit: öre-aritmetik, datum, moms, valuta/aktier/lager, HTTP-kanten, negativa rapporter.

Fokus: verkliga kantfallsbuggar (duplicerar inte test_validation/test_inputs/test_security).
"""
import datetime as dt
from pathlib import Path

import pytest

from app import models
from app.db import init_db, make_engine, make_session_factory
from app.services import (
    MAX_ORE,
    ValidationError,
    annulera,
    arsavslut,
    balansrapport,
    bokslutstabla,
    create_verifikation,
    expand_moms,
    konto_saldon,
    nyckeltal,
    resultatrapport,
    sie4_export,
    sparra_ar,
    till_ore,
)
from tests.helpers import get_org, seed_kontoplan

SEED = Path(__file__).resolve().parents[1] / "seed" / "kontoplan.json"


@pytest.fixture()
def db():
    engine = make_engine("sqlite://")
    init_db(engine)
    s = make_session_factory(engine)()
    seed_kontoplan(s)
    get_org(s)
    yield s
    s.close()


def _ver(db, datum, rader, text="Edge"):
    return create_verifikation(db, get_org(db).id, datum, text, rader)


# =====================================================================
# 1. Öre-aritmetik och avrundning
# =====================================================================

def test_till_ore_max_grans_exakt():
    assert till_ore("99999999.99", "x") == MAX_ORE  # 99 999 999,99 kr


def test_till_ore_max_grans_ett_ore_over():
    with pytest.raises(ValidationError):
        till_ore("100000000.00", "x")


def test_till_ore_halvores_varden():
    # Regexen tillåter max 2 decimaler: halvöresvärden måste avvisas, aldrig
    # tyst avrundas (tyst avrundning skulle snedvrida debet==kredit-kontrollen)
    assert till_ore("0.50", "x") == 50
    with pytest.raises(ValidationError):
        till_ore("12.345", "x")
    with pytest.raises(ValidationError):
        till_ore("0.005", "x")


def test_expand_moms_brutto_255_25procent_jamn_avrundning(db):
    # brutto 255 kr @25% => netto exakt 204 kr, moms 51 kr
    rader = expand_moms(db, [{"konto_nummer": "3001", "kredit": "255",
                              "moms_sats": 25, "brutto": True}])
    assert len(rader) == 2
    netto, moms = rader
    assert netto["konto_nummer"] == "3001" and netto["kredit"] == 204.0
    assert moms["konto_nummer"] == 2611 and moms["kredit"] == 51.0  # BAS: utgående 25 %


def test_expand_moms_udTemplate_udda_belopp(db):
    # brutto 333 kr @12%: netto 33 300*100//112 = 29 732 öre (nedavrundning),
    # moms = resten 3 568 — netto+moms == brutto alltid (restmetoden)
    rader = expand_moms(db, [{"konto_nummer": "3001", "kredit": "333",
                              "moms_sats": 12, "brutto": True}])
    netto, moms = rader
    assert netto["kredit"] == 297.32
    assert moms["kredit"] == 35.68


def test_expand_moms_ore_exakt_total(db):
    # netto (nedavrundat) + moms == brutto i öre, för alla satser
    for sats in (25, 12, 6):
        brutto = 12345  # 123,45 kr
        rader = expand_moms(db, [{"konto_nummer": "4000", "debet": "123.45",
                                  "moms_sats": sats, "brutto": True}])
        netto_ore = round(rader[0]["debet"] * 100)
        moms_ore = round(rader[1]["debet"] * 100)
        assert netto_ore + moms_ore == brutto
        assert rader[1]["konto_nummer"] == 2641  # BAS: debiterad ingående moms


def test_verifikation_max_belopp_per_rad_balanserar(db):
    org = get_org(db).id
    maxkr = f"{MAX_ORE / 100:.2f}"
    ver = _ver(db, dt.date(2026, 3, 1), [
        {"konto_nummer": "1930", "debet": maxkr, "kredit": ""},
        {"konto_nummer": "2018", "debet": "", "kredit": maxkr},
    ])
    assert ver.rader[0].debet_ore == MAX_ORE


def test_verifikation_ett_ore_over_max_avvisas(db):
    org = get_org(db).id
    with pytest.raises(ValidationError):
        create_verifikation(db, org, dt.date(2026, 3, 1), "För stort", [
            {"konto_nummer": "1930", "debet": "100000000.00", "kredit": ""},
            {"konto_nummer": "2018", "debet": "", "kredit": "100000000.00"},
        ])


def test_stor_verifikation_200_rader(db):
    org = get_org(db).id
    rader = []
    for i in range(199):
        rader.append({"konto_nummer": "4000", "debet": "1.01", "kredit": ""})
    rader.append({"konto_nummer": "1930", "debet": "", "kredit": f"{199 * 1.01:.2f}"})
    ver = create_verifikation(db, org, dt.date(2026, 3, 1), "Massa rader", rader)
    assert len(ver.rader) == 200
    saldon = konto_saldon(db, org, 2026)
    assert saldon[4000] == 20099  # 199 × 1,01 kr


def test_udda_ore_balans_via_tre_rader(db):
    # 3 rader som bara balanserar tillsammans: 0,33 + 0,33 + 0,34
    ver = _ver(db, dt.date(2026, 3, 1), [
        {"konto_nummer": "4000", "debet": "0.33", "kredit": ""},
        {"konto_nummer": "4515", "debet": "0.33", "kredit": ""},
        {"konto_nummer": "5410", "debet": "0.34", "kredit": ""},
        {"konto_nummer": "1930", "debet": "", "kredit": "1.00"},
    ])
    saldon = konto_saldon(db, get_org(db).id, 2026)
    assert saldon[4000] == 33 and saldon[4515] == 33 and saldon[1930] == -100


# =====================================================================
# 2. Datum
# =====================================================================

def test_bokslut_årsskifte_arsavslut_dateras_nasta_ar(db):
    _ver(db, dt.date(2025, 12, 31), [
        {"konto_nummer": "3001", "debet": "", "kredit": "1000"},
        {"konto_nummer": "1930", "debet": "1000", "kredit": ""},
    ])
    ver = arsavslut(db, get_org(db).id, 2025)
    assert ver.datum == dt.date(2026, 1, 1)
    # årets rapporter förblir intakta (överföringen ligger i 2026)
    assert resultatrapport(db, get_org(db).id, 2025)["summa_intakter"] == 100000


def test_skottar_29_februari(db):
    ver = _ver(db, dt.date(2024, 2, 29), [
        {"konto_nummer": "1930", "debet": "1.00", "kredit": ""},
        {"konto_nummer": "3001", "debet": "", "kredit": "1.00"},
    ])
    assert ver.datum == dt.date(2024, 2, 29)
    assert ver.year == 2024


def test_konto_saldon_till_ar_kumulativt(db):
    org = get_org(db).id
    for ar, belopp in ((2024, "10"), (2025, "20"), (2026, "30")):
        _ver(db, dt.date(ar, 6, 1), [
            {"konto_nummer": "1930", "debet": belopp, "kredit": ""},
            {"konto_nummer": "3001", "debet": "", "kredit": belopp},
        ])
    assert konto_saldon(db, org, till_ar=2025)[1930] == 3000
    assert konto_saldon(db, org, till_ar=2026)[1930] == 6000
    assert konto_saldon(db, org, 2025)[1930] == 2000


def test_arsavslut_tva_ganger_dokumenterad_begransning(db):
    """Känd begränsning: årsöverföringen dateras år+1, så konto_saldon(ar)
    ser resultatkontona oförändrade — andra körningen skapar EN TILL
    överföring med samma saldon (dubbel överföring till eget kapital).
    Dokumenterat beteende, inte fixat (designbeslut: idempotens vore en
    tillståndsändring i modellen)."""
    org = get_org(db).id
    _ver(db, dt.date(2025, 12, 31), [
        {"konto_nummer": "3001", "debet": "", "kredit": "1000"},
        {"konto_nummer": "1930", "debet": "1000", "kredit": ""},
    ])
    arsavslut(db, org, 2025)
    arsavslut(db, org, 2025)  # skapar en andra överföring — ingen spärr finns
    transfer = [v for v in db.query(models.Verifikation).all()
                if v.text.startswith("Årsöverföring")]
    assert len(transfer) == 2  # dokumenterat: två överföringar skapas


def test_sparrat_ar_blockerar_ny_bokforing(db):
    org = get_org(db).id
    sparra_ar(db, org, 2025)
    with pytest.raises(ValidationError):
        _ver(db, dt.date(2025, 6, 1), [
            {"konto_nummer": "1930", "debet": "1.00", "kredit": ""},
            {"konto_nummer": "3001", "debet": "", "kredit": "1.00"},
        ])
    # annat år fortfarande öppet
    _ver(db, dt.date(2026, 6, 1), [
        {"konto_nummer": "1930", "debet": "1.00", "kredit": ""},
        {"konto_nummer": "3001", "debet": "", "kredit": "1.00"},
    ])


def test_sparrat_ar_blockerar_annulering_av_gammal_verifikation(db):
    org = get_org(db).id
    ver = _ver(db, dt.date(2025, 6, 1), [
        {"konto_nummer": "1930", "debet": "1.00", "kredit": ""},
        {"konto_nummer": "3001", "debet": "", "kredit": "1.00"},
    ])
    sparra_ar(db, org, 2025)
    with pytest.raises(ValidationError):
        annulera(db, ver)


def test_sie4_export_ar_utan_verifikationer(db):
    org = get_org(db)
    text = sie4_export(db, org, 2031)
    assert "#RAR 0 20310101 20311231" in text
    assert "#VER" not in text
    assert text.rstrip().endswith("#UB")


# =====================================================================
# 6. Rapporter med negativt resultat / negativt eget kapital
# =====================================================================

def test_rapport_bara_kostnader_negativt_resultat(db):
    org = get_org(db).id
    _ver(db, dt.date(2026, 3, 1), [
        {"konto_nummer": "5410", "debet": "5000", "kredit": ""},
        {"konto_nummer": "1930", "debet": "", "kredit": "5000"},
    ])
    res = resultatrapport(db, org, 2026)
    assert res["summa_intakter"] == 0
    assert res["summa_kostnader"] == 500000
    assert res["resultat"] == -500000
    tal = nyckeltal(db, org, 2026)  # får inte krascha
    assert tal["detaljer"]["resultat"] == -500000


def test_rapport_utan_kapitalinsattning_negativt_eget_kapital(db):
    """Karl sett detta i riktig data: kostnader utan kapitalinsättning
    => negativt eget kapital. Rapporten ska hantera det snyggt (inte
    krascha, inte kasta ut posten) och bokslutstablån ska balansera."""
    org = get_org(db).id
    # finansierat via banklån, sedan kostnad
    _ver(db, dt.date(2026, 2, 1), [
        {"konto_nummer": "1930", "debet": "300", "kredit": ""},
        {"konto_nummer": "2350", "debet": "", "kredit": "300"},
    ])
    _ver(db, dt.date(2026, 3, 1), [
        {"konto_nummer": "5410", "debet": "1000", "kredit": ""},
        {"konto_nummer": "1930", "debet": "", "kredit": "1000"},
    ])
    bal = balansrapport(db, org, 2026)
    assert (1930, -70000) in [(kn, s) for kn, n, s in bal["tillgangar"]]

    # simulera årsöverföring av förlusten till eget kapital (2018 får debetsaldo)
    _ver(db, dt.date(2027, 1, 1), [
        {"konto_nummer": "2018", "debet": "700", "kredit": ""},  # eget kapital negativt
        {"konto_nummer": "5410", "debet": "", "kredit": "700"},
    ])
    tal = nyckeltal(db, org, 2026)
    # kapitalkonton (0) + årets resultat (-1000 kr) — överföringen ligger i 2027
    assert tal["detaljer"]["eget_kapital"] == -100000  # negativt, rapporterat som det är
    # soliditet med negativ nämnare och täljare: positiv kvot (misvisande men kraschar ej)
    assert tal["soliditet"] == round(-100000 / -70000, 3)

    # bokslutstablå: negativt eget kapital ska ingå och summorna ska stämma
    tab = bokslutstabla(db, org, 2026)
    assert tab["summa_tillgangar"] == tab["summa_kapital_skulder"]
