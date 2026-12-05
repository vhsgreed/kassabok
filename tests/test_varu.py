"""Sprint 3 (kap 5): varutransaktioner, reskontra, bruttoresultat — orakel från boken.

Orakel (övning 5.1, Importgross AB, s. 68-69 + lösning):
- fakturor leverantörer 4 000 tkr, till kunder 4 700 tkr
- kreditnotor: leverantörer 160 tkr, till kunder 135 tkr
- frakt/tull 75 tkr belastar varuinköpen
- lager IB 250 tkr, inventerat UB 300 tkr
→ kostnad sålda varor 3 865, nettoförsäljning 4 565, bruttovinst 700 tkr
  (pålägg ≈ 18,1 %, marginal ≈ 15,3 %), lagersaldo 300 tkr.
Alla belopp i öre × 100 (tkr → 100 000 öre). moms_sats=0 för att matcha övningen.
"""
import datetime as dt

import pytest

from app.services import (
    betalning_kund,
    betalning_leverantor,
    bruttoresultat,
    create_verifikation,
    frakt_tull_inkop,
    lager_avstamning,
    varuforsaljning,
    varuinkop,
)
from tests.helpers import get_org, seed_kontoplan

TKR = 100000  # 1 tkr i öre


@pytest.fixture()
def org(db_session):
    seed_kontoplan(db_session)
    return get_org(db_session)


def _saldo(db, org_id, konto, ar=2026):
    from app.services import konto_saldon
    return konto_saldon(db, org_id, ar).get(konto, 0)


def _importgross_ar(org, db_session):
    """Bokför hela övning 5.1 enligt bokens konteringar (moms=0)."""
    varuinkop(db_session, org.id, dt.date(2026, 3, 1), 4000 * TKR, moms_sats=0)
    frakt_tull_inkop(db_session, org.id, dt.date(2026, 3, 15), 75 * TKR)
    varuinkop(db_session, org.id, dt.date(2026, 5, 1), 160 * TKR, moms_sats=0, kreditnota=True)
    varuforsaljning(db_session, org.id, dt.date(2026, 4, 1), 4700 * TKR, moms_sats=0)
    varuforsaljning(db_session, org.id, dt.date(2026, 7, 1), 135 * TKR, moms_sats=0, kreditnota=True)
    create_verifikation(db_session, org.id, dt.date(2026, 1, 1), "ingående lager", [
        {"konto_nummer": "1410", "debet": "250000.00", "kredit": ""},
        {"konto_nummer": "2018", "debet": "", "kredit": "250000.00"},
    ])


def test_ov51_kostnad_sjlda_varor_3865(org, db_session):
    """Lösning: 4000 = 4 000 + 250 (uttag) + 75 (frakt) - 160 (kreditnota) - 300 (inpriser) = 3 865."""
    _importgross_ar(org, db_session)
    lager_avstamning(db_session, org.id, 2026, 300 * TKR)
    assert _saldo(db_session, org.id, 4000) == 3865 * TKR


def test_ov51_nettoforsaljning_4565(org, db_session):
    _importgross_ar(org, db_session)
    assert _saldo(db_session, org.id, 3001) == -(4700 - 135) * TKR  # kreditsaldo


def test_ov51_bruttovinst_700_med_palagg_och_marginal(org, db_session):
    _importgross_ar(org, db_session)
    lager_avstamning(db_session, org.id, 2026, 300 * TKR)
    b = bruttoresultat(db_session, org.id, 2026)
    assert b["bruttovinst"] == 700 * TKR
    assert b["palagg"] == pytest.approx(700 / 3865, abs=0.001)   # ≈ 18,1 %
    assert b["marginal"] == pytest.approx(700 / 4565, abs=0.001)  # ≈ 15,3 %


def test_ov51_lagersaldo_300(org, db_session):
    _importgross_ar(org, db_session)
    lager_avstamning(db_session, org.id, 2026, 300 * TKR)
    assert _saldo(db_session, org.id, 1410) == 300 * TKR


def test_ov51_reskontra_betalningar_nollar(org, db_session):
    """Reskontra: fakturor + betalningar + kreditnotor → 1510/2440 i balans."""
    _importgross_ar(org, db_session)
    betalning_kund(db_session, org.id, dt.date(2026, 8, 1), (4700 - 135) * TKR)
    betalning_leverantor(db_session, org.id, dt.date(2026, 8, 2), (4000 - 160) * TKR)  # frakten gick direkt via 1910
    assert _saldo(db_session, org.id, 1510) == 0
    assert _saldo(db_session, org.id, 2440) == 0


def test_varuinkop_med_moms_rader(org, db_session):
    """Momsvariation: inköp 10 000 ex moms, 25 % → 4000 10 000, 2641 2 500, 2440 12 500."""
    ver = varuinkop(db_session, org.id, dt.date(2026, 2, 1), 1000000, moms_sats=25)
    rader = {r.konto_nummer: (r.debet_ore, r.kredit_ore) for r in ver.rader}
    assert rader[4000] == (1000000, 0)
    assert rader[2641] == (250000, 0)
    assert rader[2440] == (0, 1250000)


def test_varuforsaljning_med_moms_och_momsrapport(org, db_session):
    """Försäljning 16 000 ex moms 25 % → moms att betala 4 000 - 2 500 = 1 500."""
    varuinkop(db_session, org.id, dt.date(2026, 2, 1), 1000000, moms_sats=25)
    varuforsaljning(db_session, org.id, dt.date(2026, 3, 1), 1600000, moms_sats=25)
    from app.services import momsrapport
    m = momsrapport(db_session, org.id)
    assert m["att_betala"] == 150000  # 1 500 kr


def test_kreditnota_kund_minskar_utgande_moms(org, db_session):
    varuforsaljning(db_session, org.id, dt.date(2026, 3, 1), 1600000, moms_sats=25)
    varuforsaljning(db_session, org.id, dt.date(2026, 4, 1), 400000, moms_sats=25, kreditnota=True)
    from app.services import momsrapport
    m = momsrapport(db_session, org.id)
    assert m["att_betala"] == 300000  # 3 000 kr (öre)
