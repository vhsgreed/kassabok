"""Sprint 1 (kap 3): periodisering och avskrivningar — oracle från boken.

Orakel:
- Övning 3.7 (s. 38): upplupen kostnad 14 000 kr annonser; resultat 36 000 kr; återföring året efter.
- Övning 3.8 (s. 39): upplupen ränta 90 000 × 12 % × 4/12 = 3 600 kr.
- Lösning 2.6: avskrivning maskiner 12 000 kr, 25 % = 3 000 kr/år.
- Bokbild 3:6 (s. 62): bilar 500 tkr + 800 tkr, 5 år → år 1: 100 tkr, år 2: 260 tkr, ack 360 tkr.
"""
import datetime as dt

import pytest

from app.models import Anlaggningstillgang
from app.services import (
    annulera,
    aterfor_periodisering,
    avsattning_periodiseringsfond,
    avskrivning_for_ar,
    bokfor_avskrivningar,
    create_verifikation,
    forutbetald_intakt,
    forutbetald_kostnad,
    konto_saldon,
    obeskattade_reserver,
    resultatrapport,
    upplosning_periodiseringsfond,
    upplupen_intakt,
    upplupen_kostnad,
)


def _konto_saldo(db, org_id, konto, ar=None):
    return konto_saldon(db, org_id, ar).get(konto, 0)
from tests.helpers import get_org, seed_kontoplan


@pytest.fixture()
def org(db_session):
    seed_kontoplan(db_session)
    return get_org(db_session)


def _resultat_for(db, org_id, konto_nummer, ar):
    """Årets belopp (öre) för konto ur ar-filtrerad resultatrapport."""
    res = resultatrapport(db, org_id, ar)
    for kn, _, belopp in res["intakter"] + res["kostnader"]:
        if kn == konto_nummer:
            return belopp  # listorna är i öre
    return 0


# ---------- övning 3.7: upplupna, ännu ej betalda, kostnader ----------
def test_ov37a_upplupen_kostnad_bokslut(org, db_session):
    """Alfa AB: annonser 10 000 + 12 000 betalda; decembers 14 000 ej fakturerad."""
    datum_bet = lambda d: dt.date(2026, 10, 31) if d == 10 else dt.date(2026, 11, 30)
    from app.services import create_verifikation
    for belopp, d in ((10000, dt.date(2026, 10, 31)), (12000, dt.date(2026, 11, 30))):
        create_verifikation(db_session, org.id, d, "annons betald", [
            {"konto_nummer": "6560", "debet": str(belopp), "kredit": ""},
            {"konto_nummer": "1930", "debet": "", "kredit": str(belopp)},
        ])
    ver = upplupen_kostnad(db_session, org.id, dt.date(2026, 12, 31), 6560, 14000, "Upplupna annonser")
    rader = {r.konto_nummer: (r.debet_ore, r.kredit_ore) for r in ver.rader}
    assert rader[6560] == (1400000, 0)       # debet 14 000 kr
    assert rader[2990] == (0, 1400000)       # kredit interimsskuld 14 000 kr
    assert _resultat_for(db_session, org.id, 6560, 2026) == 3600000  # 36 000 kr


def test_ov37b_atervinna_interimsskuld_nasta_ar(org, db_session):
    """3.7b enligt återföringsmetoden: periodiseringen återförs 1 jan,
    fakturan bokförs sedan som full kostnad → netto kostnad 20x2 = 0."""
    from app.services import create_verifikation
    for belopp, d in ((10000, dt.date(2026, 10, 31)), (12000, dt.date(2026, 11, 30))):
        create_verifikation(db_session, org.id, d, "annons betald", [
            {"konto_nummer": "6560", "debet": str(belopp), "kredit": ""},
            {"konto_nummer": "1930", "debet": "", "kredit": str(belopp)},
        ])
    ver = upplupen_kostnad(db_session, org.id, dt.date(2026, 12, 31), 6560, 14000)
    mot = aterfor_periodisering(db_session, ver, dt.date(2027, 1, 1), "Återföring upplupna annonser")
    from app.services import create_verifikation
    create_verifikation(db_session, org.id, dt.date(2027, 1, 10), "annonsfaktura betald", [
        {"konto_nummer": "6560", "debet": "14000", "kredit": ""},
        {"konto_nummer": "1930", "debet": "", "kredit": "14000"},
    ])
    assert _resultat_for(db_session, org.id, 6560, 2027) == 0
    assert _resultat_for(db_session, org.id, 6560, 2026) == 3600000  # 2026 orörd: 36 000 kr


# ---------- övning 3.8: upplupna intäkter ----------
def test_ov38a_upplupen_ranta(org, db_session):
    """Beta AB: lån 90 000 kr från 1 sep, 12 % → upplupen ränta 4/12 år = 3 600 kr."""
    from app.services import create_verifikation
    create_verifikation(db_session, org.id, dt.date(2026, 9, 1), "lån till anställd", [
        {"konto_nummer": "1510", "debet": "90000", "kredit": ""},
        {"konto_nummer": "1930", "debet": "", "kredit": "90000"},
    ])
    ver = upplupen_intakt(db_session, org.id, dt.date(2026, 12, 31), 8420, 3600, "Upplupen ränta")
    rader = {r.konto_nummer: (r.debet_ore, r.kredit_ore) for r in ver.rader}
    assert rader[1790] == (360000, 0)        # debet interimsfordring 3 600 kr
    assert rader[8420] == (0, 360000)        # kredit ränteintäkt 3 600 kr
    assert _resultat_for(db_session, org.id, 8420, 2026) == 360000


def test_ov38b_ranta_erhallen_nasta_ar(org, db_session):
    """3.8b: 10 800 ränta erhållen 20x2 → 3 600 är upplupen, 7 200 ny intäkt."""
    upplupen_intakt(db_session, org.id, dt.date(2026, 12, 31), 8420, 3600)
    from app.services import create_verifikation
    create_verifikation(db_session, org.id, dt.date(2027, 8, 31), "ränta + amortering", [
        {"konto_nummer": "1930", "debet": "40800", "kredit": ""},   # 10 800 ränta + 30 000 amortering
        {"konto_nummer": "1790", "debet": "", "kredit": "3600"},   # kvitta upplupen
        {"konto_nummer": "8420", "debet": "", "kredit": "7200"},   # ny ränteintäkt
        {"konto_nummer": "1510", "debet": "", "kredit": "30000"},  # amortering
    ])
    assert _resultat_for(db_session, org.id, 8420, 2027) == 720000  # 7 200 kr


# ---------- förutbetalda kostnader/intäkter ----------
def test_forutbetald_kostnad_minskar_aret_kostnad(org, db_session):
    """Försäkring 12 000 betalad 1 dec, halva gäller nästa år → 6 000 förutbetald."""
    from app.services import create_verifikation
    create_verifikation(db_session, org.id, dt.date(2026, 12, 1), "försäkring betald", [
        {"konto_nummer": "5310", "debet": "12000", "kredit": ""},
        {"konto_nummer": "1930", "debet": "", "kredit": "12000"},
    ])
    forutbetald_kostnad(db_session, org.id, dt.date(2026, 12, 31), 5310, 6000)
    assert _resultat_for(db_session, org.id, 5310, 2026) == 600000  # 6 000 kr kvar i år


def test_forutbetald_intakt_minskar_aret_intakt(org, db_session):
    """Hyra in mottagen 1 dec för 3 mån (2 100 kr, 700/mån) → 1 400 förutbetald."""
    from app.services import create_verifikation
    create_verifikation(db_session, org.id, dt.date(2026, 12, 1), "hyra mottagen", [
        {"konto_nummer": "1930", "debet": "2100", "kredit": ""},
        {"konto_nummer": "3960", "debet": "", "kredit": "2100"},
    ])
    forutbetald_intakt(db_session, org.id, dt.date(2026, 12, 31), 3960, 1400)
    assert _resultat_for(db_session, org.id, 3960, 2026) == 70000  # 700 kr i år


# ---------- avskrivningar ----------
def _tillgang(org, konto=1220, ack=1229, avsk=7832, varde=12000000, manader=48, anskaffad=dt.date(2026, 1, 1), namn="Inventarier"):
    return Anlaggningstillgang(organization_id=org.id, namn=namn, konto_nummer=konto,
                               ack_konto_nummer=ack, avskrivningskonto_nummer=avsk,
                               anskaffad=anskaffad, anskaffningsvarde_ore=varde,
                               livstid_manader=manader)


def test_los26_avskrivning_25_procent(org, db_session):
    """Lösning 2.6: maskiner 12 000 kr, 25 % ekonomisk livstid → 3 000 kr/år."""
    tg = _tillgang(org, konto=1220, ack=1229, varde=1200000, manader=48, namn="Maskiner")
    db_session.add(tg)
    db_session.commit()
    ver = bokfor_avskrivningar(db_session, org.id, 2026)
    rader = {r.konto_nummer: (r.debet_ore, r.kredit_ore) for r in ver.rader}
    assert rader[7832] == (300000, 0)        # debet avskrivningskostnad 3 000 kr
    assert rader[1229] == (0, 300000)        # kredit ack 3 000 kr


def test_bild36_nyforvarv_paa_hela_aret(org, db_session):
    """Bild 3:6: bilar 500 tkr år 1, +800 tkr år 2, 5 år → 100 tkr, 260 tkr, ack 360 tkr."""
    db_session.add(_tillgang(org, konto=1220, ack=1229, varde=50000000, manader=60,
                             anskaffad=dt.date(2025, 1, 1), namn="Bil 1"))
    db_session.commit()
    bokfor_avskrivningar(db_session, org.id, 2025)
    db_session.add(_tillgang(org, konto=1220, ack=1229, varde=80000000, manader=60,
                             anskaffad=dt.date(2026, 6, 1), namn="Bil 2"))
    db_session.commit()
    bokfor_avskrivningar(db_session, org.id, 2026)
    tg1 = db_session.query(Anlaggningstillgang).filter_by(namn="Bil 1").one()
    tg2 = db_session.query(Anlaggningstillgang).filter_by(namn="Bil 2").one()
    # per tillgång: bil1 100 tkr/år (500/5), bil2 160 tkr (800/5) → totalt 260 tkr år 2,
    # ack 360 tkr enligt bild 3:6
    assert tg1.avskrivet_ore == 20000000     # 100 + 100 tkr
    assert tg2.avskrivet_ore == 16000000     # 160 tkr (inköpsår, helår)
    assert tg1.avskrivet_ore + tg2.avskrivet_ore == 36000000


def test_avskrivning_idempotent_per_ar(org, db_session):
    db_session.add(_tillgang(org))
    db_session.commit()
    v1 = bokfor_avskrivningar(db_session, org.id, 2026)
    assert bokfor_avskrivningar(db_session, org.id, 2026) is None  # redan bokfört
    tg = db_session.query(Anlaggningstillgang).one()
    assert tg.avskrivet_ore == 3000000       # 12 000 × 25 %


def test_avskrivning_kappas_och_nollar(org, db_session):
    """8 000 kr, 48 mån = 2 000/år → år 4: 2 000, år 5: 0."""
    db_session.add(_tillgang(org, varde=800000, manader=48))
    db_session.commit()
    for ar in (2026, 2027, 2028, 2029):
        bokfor_avskrivningar(db_session, org.id, ar)
    tg = db_session.query(Anlaggningstillgang).one()
    assert tg.avskrivet_ore == 800000        # helt avskriven
    assert avskrivning_for_ar(tg, 2030) == 0
    assert bokfor_avskrivningar(db_session, org.id, 2030) is None


def test_avskrivning_inga_tillgangar_ger_none(org, db_session):
    assert bokfor_avskrivningar(db_session, org.id, 2026) is None


# ---------- rapportkoppling ----------
def test_balans_rapporterar_interim_rader(org, db_session):
    """Interimsfordringar (1xxx) som tillgång, upplupna kostnader (2990) som skuld."""
    from app.services import balansrapport
    upplupen_kostnad(db_session, org.id, dt.date(2026, 12, 31), 6560, 14000)
    upplupen_intakt(db_session, org.id, dt.date(2026, 12, 31), 8420, 3600)
    bal = balansrapport(db_session, org.id)
    bal = balansrapport(db_session, org.id, 2026)
    till = {kn: v for kn, _, v in bal["tillgangar"]}
    skul = {kn: v for kn, _, v in bal["skulder"]}
    assert till.get(1790) == 360000   # interimsfordring 3 600 kr
    assert skul.get(2990) == 1400000  # upplupna kostnader 14 000 kr


def test_annulera_avskrivning_rullar_tillbaka_tillstand(org, db_session):
    """Annullerad avskrivningsverifikation måste rulla tillbaka avskrivet_ore/tom_ar
    så att avskrivningen kan göras om (granskningsfynd 2026-09-15)."""
    db_session.add(_tillgang(org))  # 12 000 kr, 48 mån
    db_session.commit()
    ver = bokfor_avskrivningar(db_session, org.id, 2026)
    tg = db_session.query(Anlaggningstillgang).one()
    assert tg.avskrivet_ore == 3000000
    annulera(db_session, ver)
    db_session.refresh(tg)
    assert tg.avskrivet_ore == 0
    assert tg.avskrivet_tom_ar is None
    # kan göras om
    ver2 = bokfor_avskrivningar(db_session, org.id, 2026)
    assert ver2 is not None


# ---------- kap 8: periodiseringsfonder (övning 8.1, AB Syntacs) ----------
def test_ov81_avsattning_max_25_procent(org, db_session):
    """8.1a: resultat 200 000, max 25 % → 50 000 till 2126 (BAS: 2120 + sista siffran i året)
    via 8811; 2124 (20x4) 60 000 orörd."""
    create_verifikation(db_session, org.id, dt.date(2026, 1, 1), "fond 20x4", [
        {"konto_nummer": "8811", "debet": "60000", "kredit": ""},
        {"konto_nummer": "2124", "debet": "", "kredit": "60000"},
    ])
    avsattning_periodiseringsfond(db_session, org.id, 2026, 5000000)  # 25 % × 200 000 = 50 000
    assert obeskattade_reserver(db_session, org.id, 2026) == 11000000  # 60 000 + 50 000
    assert _konto_saldo(db_session, org.id, 8811, 2026) == 11000000
    assert _konto_saldo(db_session, org.id, 2124, 2026) == -6000000
    assert _konto_saldo(db_session, org.id, 2126, 2026) == -5000000


def test_ov81b_upplosning_oekar_vinsten(org, db_session):
    """8.1b: upplösning av 20x4-fonden 60 000 via 8810 → högsta möjliga vinst."""
    create_verifikation(db_session, org.id, dt.date(2026, 1, 1), "fond 20x4", [
        {"konto_nummer": "8811", "debet": "60000", "kredit": ""},
        {"konto_nummer": "2124", "debet": "", "kredit": "60000"},
    ])
    upplosning_periodiseringsfond(db_session, org.id, 2027, 6000000, fond_konto=2124)
    # saldobalans: summeras över alla år (årsfiltret visar bara årets rörelser)
    assert obeskattade_reserver(db_session, org.id) == 0
    assert _konto_saldo(db_session, org.id, 8810, 2027) == -6000000  # intäkt (kreditsaldo): ökar vinsten
