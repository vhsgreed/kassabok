"""Sprint 4 (kap 7): värdering enligt lägsta värdets princip + kundförluster.

Orakel (DNA):
- Övning 7.7 (s. 139-140): 1 000 st i lager, tillverkningskostnad 133 kr/st,
  försäljningspris 450 kr/st → lagervärde = 133 000 kr (inpris < nettoomsättningsvärde).
- Övning 7.9a (s. 141-142): MusikAB 40 000 kr, befarad förlust 40 % = 16 000;
  Ljudexperten 20 000 kr, 90 % = 18 000 → 34 000 kr på 6352/1519.
- Lösning 7.10 (Seljer & Co): ackord 30 % utdelning på 25 000 → konstaterad
  förlust 17 500 via 6351; full likvid på nedskriven fordran återför befarad förlust.
"""
import datetime as dt

import pytest

from app.services import (
    aterfor_periodisering,
    befarad_kundforlust,
    create_verifikation,
    konstaterad_kundforlust,
    lagervarde_styck,
    nedskrivning_varulager,
)
from tests.helpers import get_org, seed_kontoplan


@pytest.fixture()
def org(db_session):
    seed_kontoplan(db_session)
    return get_org(db_session)


def _saldo(db, org_id, konto, ar=None):
    from app.services import konto_saldon
    return konto_saldon(db, org_id, ar).get(konto, 0)


# ---------- lägsta värdets princip ----------
def test_ov77_lagervarde_133000(org=None, db_session=None):
    """7.7: min(133, 450) × 1 000 = 133 000 kr."""
    assert lagervarde_styck(13300, 45000) == 13300          # per st, öre
    assert lagervarde_styck(13300, 45000) * 1000 == 13300000  # 133 000 kr


def test_ov77_lagervarde_tas_Nettoomsattningsvardet_om_lagre():
    """Omvänt fall: försäljningspris under inpris → nettoomsättningsvärdet gäller."""
    assert lagervarde_styck(13300, 12000) == 12000


def test_nedskrivning_varulager_belastar_kostnad_soalda_varor(org, db_session):
    create_verifikation(db_session, org.id, dt.date(2026, 3, 1), "inköp lager", [
        {"konto_nummer": "1410", "debet": "50000", "kredit": ""},
        {"konto_nummer": "1930", "debet": "", "kredit": "50000"},
    ])
    nedskrivning_varulager(db_session, org.id, 2026, 500000)
    assert _saldo(db_session, org.id, 1410, 2026) == 4500000    # 45 000 kr
    assert _saldo(db_session, org.id, 4000, 2026) == 500000     # 5 000 kr kostnad


# ---------- befarade förluster (7.9a) ----------
def test_ov9a_befarade_forluster_34000(org, db_session):
    """MusikAB 16 000 + Ljudexperten 18 000 = 34 000 på 6352/1519."""
    # fordringarna på reskontran
    for kund, belopp in (("MusikAB", 40000), ("Ljudexperten", 20000)):
        create_verifikation(db_session, org.id, dt.date(2026, 6, 1), f"faktura {kund}", [
            {"konto_nummer": "1510", "debet": str(belopp), "kredit": ""},
            {"konto_nummer": "3001", "debet": "", "kredit": str(belopp)},
        ])
    befarad_kundforlust(db_session, org.id, dt.date(2026, 12, 31), 1600000, "MusikAB 40 %")
    befarad_kundforlust(db_session, org.id, dt.date(2026, 12, 31), 1800000, "Ljudexperten 90 %")
    assert _saldo(db_session, org.id, 6352, 2026) == 3400000    # 34 000 kr kostnad
    assert _saldo(db_session, org.id, 1519, 2026) == -3400000   # avräkningspost tillgångssidan
    assert _saldo(db_session, org.id, 1510, 2026) == 6000000    # fordran nominellt kvar
    # bokens resultat-/balansräkning: 6352 i resultatet, 1519 bland omsättningstillgångarna
    from app.services import balansrapport, resultatrapport
    res = resultatrapport(db_session, org.id, 2026)
    assert any(kn == 6352 and s == 3400000 for kn, _, s in res["kostnader"])
    bal = balansrapport(db_session, org.id, 2026)
    assert any(kn == 1519 and s == -3400000 for kn, _, s in bal["tillgangar"])


# ---------- konstaterade förluster (lösning 7.10) ----------
def test_konstaterad_forlust_med_utdelning_30_procent(org, db_session):
    """Arborr: 25 000 nominell, tidigare nedskriven 90 %, ackord med 30 % utdelning.
    Konstaterad förlust = 25 000 - 7 500 = 17 500 på 6351; fordran avlägsnas."""
    ver = create_verifikation(db_session, org.id, dt.date(2026, 1, 1), "fordran Arborr", [
        {"konto_nummer": "1510", "debet": "25000", "kredit": ""},
        {"konto_nummer": "2018", "debet": "", "kredit": "25000"},
    ])
    mot = konstaterad_kundforlust(db_session, org.id, dt.date(2026, 12, 15),
                                  nominell_ore=2500000, utdelning_ore=750000,
                                  text="Arborr ackord, utdelning 30 %")
    rader = {r.konto_nummer: (r.debet_ore, r.kredit_ore) for r in mot.rader}
    assert rader[1930] == (750000, 0)        # utdelning
    assert rader[6351] == (1750000, 0)       # konstaterad förlust 17 500 kr
    assert rader[1510] == (0, 2500000)       # fordran bort
    assert _saldo(db_session, org.id, 1510, 2026) == 0


def test_konstaterad_forlust_utan_utdelning(org, db_session):
    """B&C-mönster: konkurs, ingen utdelning påräknad → hela fordran till 6351."""
    create_verifikation(db_session, org.id, dt.date(2026, 2, 1), "fordran", [
        {"konto_nummer": "1510", "debet": "40000", "kredit": ""},
        {"konto_nummer": "3001", "debet": "", "kredit": "40000"},
    ])
    konstaterad_kundforlust(db_session, org.id, dt.date(2026, 12, 15), nominell_ore=4000000)
    assert _saldo(db_session, org.id, 6351, 2026) == 4000000
    assert _saldo(db_session, org.id, 1510, 2026) == 0


def test_full_likvid_paa_nedskriven_fordran_aterfor_befarad_forlust(org, db_session):
    """Cebra-mönster: 12 500 fullt betald trots 80 % nedskrivning föregående år.
    Betalning kvittar fordran; återföringen nollställer 6352 netto."""
    create_verifikation(db_session, org.id, dt.date(2026, 1, 1), "fordran Cebra", [
        {"konto_nummer": "1510", "debet": "12500", "kredit": ""},
        {"konto_nummer": "2018", "debet": "", "kredit": "12500"},
    ])
    prov = befarad_kundforlust(db_session, org.id, dt.date(2026, 12, 31), 10000, "Cebra 80 %")
    # nästa år: full likvid + återföring av bokslutsnoteringen
    create_verifikation(db_session, org.id, dt.date(2027, 3, 1), "betalning Cebra", [
        {"konto_nummer": "1930", "debet": "12500", "kredit": ""},
        {"konto_nummer": "1510", "debet": "", "kredit": "12500"},
    ])
    aterfor_periodisering(db_session, prov, dt.date(2027, 1, 1))
    assert _saldo(db_session, org.id, 1510) == 0              # alla år: fordran borta
    assert _saldo(db_session, org.id, 6352) == 0              # netto noll efter återföring
    assert _saldo(db_session, org.id, 1519) == 0
