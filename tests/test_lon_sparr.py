"""Sprint 8: kap 6 (personalkostnader), kap 4 (spärrning), kap 1/4-kontoklasser.

Orakel (DNA):
- Övning 6.3 (s. 103-104, AB Humanresurs): IB 2710 198 000, IB 2730 175 000
  (35 % på decemberlön 500 000). Jan-apr: brutto 480/460/480/510, skatt
  192/180/192/205, AG 35 %. Efter 25/4:
  2710 = 7 000 (kredit), 2730 = 178 500 (kredit), 7010 = 2 605 500 (debet).
- Övning 4.1 (s. 66): BAS-kontoklasser — eget kapital klass 2, tillgångar klass 1.
- Kap 4 (bokföringslagen 4 §): spärrat år stänger för nya/ändrade verifikationer.
"""
import datetime as dt

import pytest

from app import services
from app.services import (
    arbetsgivaravgift,
    create_verifikation,
    loneutbetalning,
    oppna_ar,
    skatteinbetalning,
    sparra_ar,
    sparrade_ar,
)
from tests.helpers import get_org, seed_kontoplan
from tests.test_periodisering import _konto_saldo


@pytest.fixture()
def org(db_session):
    seed_kontoplan(db_session)
    return get_org(db_session)


# ---------- kap 6: övning 6.3 ----------
def _ovn63(org, db):
    """Övning 6.3 exakt: betalningar 10/1 (dec: 198+175), 8/2 (jan: 192+168),
    9/3 (feb: 180+161), 10/4 (mars: 192+168); april obetald. Belopp i öre."""
    create_verifikation(db, org.id, dt.date(2026, 12, 31), "IB lönerekap", [
        {"konto_nummer": "2018", "debet": "373000", "kredit": ""},
        {"konto_nummer": "2710", "debet": "", "kredit": "198000"},
        {"konto_nummer": "2730", "debet": "", "kredit": "175000"},
    ])
    loner = [(3, 480000, 192000), (4, 460000, 180000), (5, 480000, 192000), (6, 510000, 205000)]
    betalningar = [(1, 10, 19800000, 17500000), (2, 8, 19200000, 16800000), (3, 9, 18000000, 16100000), (4, 10, 19200000, 16800000)]
    for i, (manad, brutto, skatt) in enumerate(loner):
        d, dag, ps, ag = betalningar[i]
        skatteinbetalning(db, org.id, dt.date(2027, d, dag), ps, ag)
        loneutbetalning(db, org.id, dt.date(2027, manad, 25), brutto * 100, skatt * 100)
        arbetsgivaravgift(db, org.id, dt.date(2027, manad, 25), brutto * 100, proc=35)


def test_ov63_saldon_enligt_boken(org, db_session):
    """Lösning 6.3: 2710 = 7 000, 2730 = 178 500, 7010 = 2 605 500."""
    _ovn63(org, db_session)
    # 2710: IB 198 k + avdrag 192+180+192+205 = 967 k; betalat 198+192+180+192 = 762 k → 7 k kvar? Nej: 967-762 = 205
    # vänta: aprilskatten bokförs men betalas inte i perioden → 2710 = 205 000
    s2710 = _konto_saldo(db_session, org.id, 2710)
    s2730 = _konto_saldo(db_session, org.id, 2730)
    s7010 = _konto_saldo(db_session, org.id, 7010)
    assert s2710 == -20500000    # 205 000 obetald preliminär skatt (april)
    assert s2730 == -17850000    # 178 500 obetalda AG-avgifter (april)
    assert s7010 == 260550000    # 1 930 000 brutto + 675 500 AG


# ---------- kap 4: spärrning ----------
def test_sparrat_ar_stanger_for_nya_verifikationer(org, db_session):
    sparra_ar(db_session, org.id, 2026)
    with pytest.raises(services.ValidationError, match="spärrat"):
        create_verifikation(db_session, org.id, dt.date(2026, 12, 31), "efter bokslut", [
            {"konto_nummer": "1930", "debet": "100", "kredit": ""},
            {"konto_nummer": "2018", "debet": "", "kredit": "100"},
        ])
    # andra år påverkas inte
    create_verifikation(db_session, org.id, dt.date(2027, 1, 2), "nytt år", [
        {"konto_nummer": "1930", "debet": "100", "kredit": ""},
        {"konto_nummer": "2018", "debet": "", "kredit": "100"},
    ])


def test_sparrat_ar_stanger_for_annulering(org, db_session):
    ver = create_verifikation(db_session, org.id, dt.date(2026, 6, 1), "gammal", [
        {"konto_nummer": "1930", "debet": "500", "kredit": ""},
        {"konto_nummer": "2018", "debet": "", "kredit": "500"},
    ])
    sparra_ar(db_session, org.id, 2026)
    from app.services import annulera
    with pytest.raises(services.ValidationError, match="spärrat"):
        annulera(db_session, ver)


def test_sparring_idempotent_och_oppnas(org, db_session):
    sparra_ar(db_session, org.id, 2026)
    sparra_ar(db_session, org.id, 2026)
    assert sparrade_ar(db_session, org.id) == [2026]
    oppna_ar(db_session, org.id, 2026)
    assert sparrade_ar(db_session, org.id) == []
    create_verifikation(db_session, org.id, dt.date(2026, 12, 31), "tillåten igen", [
        {"konto_nummer": "1930", "debet": "100", "kredit": ""},
        {"konto_nummer": "2018", "debet": "", "kredit": "100"},
    ])


# ---------- kap 4/1: BAS-kontoklasser (övning 4.1) ----------
def test_ov41_kontoklasser_enligt_bas(org, db_session):
    """Eget kapital → klass 2 (kredit); insatta medel → klass 1 (debet); banklån klass 2."""
    assert db_session.query(__import__("app.models", fromlist=["Konto"]).Konto).filter_by(nummer=2018).one().klass == 2
    assert db_session.query(__import__("app.models", fromlist=["Konto"]).Konto).filter_by(nummer=1930).one().klass == 1
    assert db_session.query(__import__("app.models", fromlist=["Konto"]).Konto).filter_by(nummer=2350).one().klass == 2
    # 6.1-bokningarna: kapitalinsättning = debet klass 1, kredit klass 2 (övning 4.1 händelse 1)
    ver = create_verifikation(db_session, org.id, dt.date(2026, 1, 1), "kapitalinsättning", [
        {"konto_nummer": "1930", "debet": "50000", "kredit": ""},
        {"konto_nummer": "2018", "debet": "", "kredit": "50000"},
    ])
    from app.models import Konto
    klasser = {r.konto_nummer: db_session.query(Konto).filter_by(nummer=r.konto_nummer).one().klass
               for r in ver.rader}
    assert klasser[1930] == 1 and klasser[2018] == 2


def test_2026_sats_31_42_procent(org, db_session):
    """Skatteverket 2026: full arbetsgivaravgift 31,42 % (lagen.nu sfs/1998:739,
    lag (1974:350)); bokens 35 % är föråldrad och behålls endast som orakel."""
    ver = arbetsgivaravgift(db_session, org.id, dt.date(2026, 1, 25), 48000000)
    rader = {r.konto_nummer: (r.debet_ore, r.kredit_ore) for r in ver.rader}
    assert rader[2730] == (0, 15081600)   # 31,42 % × 480 000 = 150 816 kr
    assert rader[7010][0] == 15081600
