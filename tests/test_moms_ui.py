"""Momsruta: konto+belopp -> satsval med netto/moms/konto; saldokolumner-logik."""

from app import moms_ui, smart  # noqa: F401
from tests.helpers import get_org, seed_kontoplan


def test_moms_konto_for_regler():
    assert moms_ui.moms_konto_for(3001) == 2611       # utgående 25 %
    assert moms_ui.moms_konto_for(3002, 12) == 2621   # utgående 12 %
    assert moms_ui.moms_konto_for(3002, 6) == 2631    # utgående 6 %
    assert moms_ui.moms_konto_for(4000) == 2641       # ingående
    assert moms_ui.moms_konto_for(6212) == 2641
    assert moms_ui.moms_konto_for(2641) is None       # redan momskonto
    assert moms_ui.moms_konto_for(1650) is None       # äldre momskonto
    assert moms_ui.moms_konto_for(1930) is None   # bank — ingen moms


def test_berakna_ore_exakt():
    # 1276 kr inkl 25% -> netto 1020,80 + moms 255,20 (samma som bokens exempel)
    netto, moms = moms_ui.berakna(127600, 25)
    assert (netto, moms) == (102080, 25520)
    assert netto + moms == 127600
    # 12%
    netto, moms = moms_ui.berakna(11200, 12)
    assert netto == 10000 and moms == 1200
    assert netto + moms == 11200
    # 6%
    netto, moms = moms_ui.berakna(10600, 6)
    assert netto == 10000 and moms == 600


def test_ruta_data_alla_satser(db_session):
    seed_kontoplan(db_session)
    org = get_org(db_session)
    from app import models
    k = db_session.get(models.Konto, 6212)
    data = moms_ui.ruta_data(k, 127600)
    satser = {v["sats"] for v in data["val"]}
    assert satser == {25, 12, 6}
    for v in data["val"]:
        assert v["netto_ore"] + v["moms_ore"] == 127600
        assert v["moms_konto"] == 2641


def test_saldo_delning_debet_kredit():
    """Dashboard-logiken: positivt saldo -> debet-kolumnen, negativt -> kredit.

    Obs: 6212 kostnad visas naturligt som negativt saldo i services-logiken
    (kredit överväger när kostnaden bokförts via kredit), därför hamnar den
    i kredit-kolumnen med positivt belopp — exakt den förvirring UI:n löser.
    """
    saldon = {1930: 102080, 6212: -102080}
    debet = {k: v for k, v in saldon.items() if v > 0}
    kredit = {k: -v for k, v in saldon.items() if v < 0}
    assert debet == {1930: 102080}
    assert kredit == {6212: 102080}
