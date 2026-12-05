"""Vakt för BAS-kontoplanen (seed/kontoplan.json).

Kontoplanen är granskad post för post mot BAS egna kontoplansfiler
(https://www.bas.se/kontoplaner/) och bas.se ändringstabell för BAS 2025.
Testerna nedan låser fast de kontonummer och namn som är lätta att råka
förväxla, och de fel som fanns i den tidigare kuraterade planen
(review 2026-09-18) så att de inte kan komma tillbaka.

Om BAS ändrar ett namn: uppdatera seed/kontoplan.json OCH referensen här,
i samma commit, med källa i commit-meddelandet.
"""
import json
from pathlib import Path

import pytest

from app import services

SEED = Path(__file__).resolve().parent.parent / "seed" / "kontoplan.json"
KONTON = {r["nummer"]: r for r in json.loads(SEED.read_text(encoding="utf-8"))}

# Konton där ett fel ger fel i bokföringen eller i momsdeklarationen.
# Namn exakt som BAS skriver dem.
REFERENS = {
    1110: "Byggnader",
    1119: "Ackumulerade avskrivningar på byggnader",
    1210: "Maskiner och andra tekniska anläggningar",
    1219: "Ackumulerade avskrivningar på maskiner och andra tekniska anläggningar",
    1220: "Inventarier och verktyg",
    1229: "Ackumulerade avskrivningar på inventarier och verktyg",
    1240: "Bilar och andra transportmedel",
    1250: "Datorer",
    1410: "Lager av råvaror",
    1460: "Lager av handelsvaror",
    1510: "Kundfordringar",
    1630: "Avräkning för skatter och avgifter (skattekonto)",
    1650: "Momsfordran",
    1690: "Fordringar för tecknat men ej inbetalt aktiekapital",
    1710: "Förutbetalda hyreskostnader",
    1730: "Förutbetalda försäkringspremier",
    1750: "Upplupna hyresintäkter",
    1760: "Upplupna ränteintäkter",
    1790: "Övriga förutbetalda kostnader och upplupna intäkter",
    1910: "Kassa",
    1930: "Företagskonto/checkkonto/affärskonto",
    2010: "Eget kapital, delägare 1",
    2019: "Årets resultat, delägare 1",
    2081: "Aktiekapital",
    2086: "Reservfond",
    2087: "Insatsemission",
    2091: "Balanserad vinst eller förlust",
    2097: "Överkursfond",
    2098: "Vinst eller förlust från föregående år",
    2099: "Årets resultat",
    2126: "Periodiseringsfond 2026",
    2350: "Andra långfristiga skulder till kreditinstitut",
    2420: "Förskott från kunder",
    2440: "Leverantörsskulder",
    2611: "Utgående moms på försäljning inom Sverige, 25 %",
    2621: "Utgående moms på försäljning inom Sverige, 12 %",
    2631: "Utgående moms på försäljning inom Sverige, 6 %",
    2641: "Debiterad ingående moms",
    2650: "Redovisningskonto för moms",
    2710: "Personalskatt",
    2730: "Lagstadgade sociala avgifter och särskild löneskatt",
    2970: "Förutbetalda intäkter",
    2990: "Övriga upplupna kostnader och förutbetalda intäkter",
    2999: "OBS-konto",
    3001: "Försäljning inom Sverige, 25 % moms",
    3002: "Försäljning inom Sverige, 12 % moms",
    3003: "Försäljning inom Sverige, 6 % moms",
    3004: "Försäljning inom Sverige, momsfri",
    4000: "Inköp av varor från Sverige",
    5010: "Lokalhyra",
    5410: "Förbrukningsinventarier",
    6110: "Kontorsmateriel",
    6212: "Mobiltelefon",
    6230: "Datakommunikation",
    6310: "Företagsförsäkringar",
    7210: "Löner till tjänstemän",
    7510: "Lagstadgade sociala avgifter",
    7820: "Avskrivningar på byggnader och markanläggningar",
    7831: "Avskrivningar på maskiner och andra tekniska anläggningar",
    7832: "Avskrivningar på inventarier och verktyg",
    7835: "Avskrivningar på datorer",
    8311: "Ränteintäkter från bank",
    8811: "Avsättning till periodiseringsfond",
    8910: "Skatt som belastar årets resultat",
    8999: "Årets resultat",
}

# Nummer som INTE finns i BAS och som tidigare användes felaktigt i seed/koden.
EJ_I_BAS = [1445, 4010, 1669, 1699, 2021, 2022, 2041, 1590, 6111, 6562, 3011, 3021, 4056]


@pytest.mark.parametrize("nummer,namn", sorted(REFERENS.items()))
def test_kontonamn_enligt_bas(nummer, namn):
    assert nummer in KONTON, f"{nummer} saknas i kontoplanen"
    assert KONTON[nummer]["namn"] == namn, (
        f"{nummer} heter '{KONTON[nummer]['namn']}' i seed, BAS säger '{namn}'")


@pytest.mark.parametrize("nummer", EJ_I_BAS)
def test_konton_utanfor_bas_finns_inte(nummer):
    assert nummer not in KONTON, f"{nummer} finns inte i BAS och ska inte seedas"


def test_struktur_och_grupp():
    for n, r in KONTON.items():
        assert 1000 <= n <= 8999, n
        assert r["namn"].strip() == r["namn"] and r["namn"], n
        assert r["grupp"] == n // 100, f"{n}: grupp ska vara {n // 100}"
        if "moms_sats" in r:
            assert r["moms_sats"] in (25, 12, 6, 0), n


def test_momssats_bara_pa_resultat_och_tillgangskonton():
    """En momssats på ett skuld- eller eget kapital-konto är ett fel i seed."""
    for n, r in KONTON.items():
        if "moms_sats" in r:
            assert 1100 <= n <= 1499 or n >= 3000, f"{n} ska inte ha momssats"


def test_kod_refererar_bara_till_konton_som_finns():
    """Alla kontonummer som services.py bokför på måste finnas i kontoplanen."""
    hardkodade = {
        services.INGAENDE_MOMS_KONTO,
        services.REDOVISNINGSKONTO_MOMS,
        services.INTERIMSFORDRINGAR,
        services.INTERIMSSKULDER_UPPLUPNA_KOSTNADER,
        services.FORUTBETALDA_INTAKTER,
        services.KUND_FORDRINGAR,
        services.LEVERANTOR_SKULDER,
        services.VARULAGER,
        services.VARUINKOP,
        *services.UTGAENDE_MOMS_KONTO.values(),
        *services.LEGACY_MOMS_KONTON,
        *services.KASSA_KONTON,
        *services.EGET_KAPITAL_FORSLAG.values(),
    }
    for kategori in services.TILLGANG_KATEGORIER.values():
        hardkodade.update(kategori["konton"])
    for typ in services.PERIODISERING_TYPER.values():
        for nyckel in ("balanskonto", "konto", "standard"):
            if isinstance(typ.get(nyckel), int):
                hardkodade.add(typ[nyckel])
    for cfg in services.RESKONTRA.values():
        hardkodade.add(cfg["konto"])
        hardkodade.add(cfg["standard"])
    saknas = sorted(n for n in hardkodade if n not in KONTON)
    assert not saknas, f"koden bokför på konton som inte finns i kontoplanen: {saknas}"


def test_periodiseringsfond_konto_foljer_bas_rullande_numrering():
    assert services.periodiseringsfond_konto(2026) == 2126
    assert services.periodiseringsfond_konto(2025) == 2125
    assert services.periodiseringsfond_konto(2030) == 2120
    for ar in range(2020, 2030):
        assert services.periodiseringsfond_konto(ar) in KONTON or ar == 2027


def test_moms_konton_ar_bara_riktiga_momskonton():
    """1660 och 1690 är koncernfordringar/aktiekapitalfordran i BAS — inte moms."""
    assert 1660 not in services.MOMS_KONTON and 1660 not in services.ALLA_MOMS_KONTON
    assert 1690 not in services.MOMS_KONTON and 1690 not in services.ALLA_MOMS_KONTON
    assert services.LEGACY_MOMS_KONTON == {1650}


def test_avskrivningskonton_matchar_tillgangsslag():
    """BAS: 7820 är byggnader, 783x maskiner/inventarier. En förväxling ger fel
    avskrivning i resultaträkningen."""
    for nyckel, kategori in services.TILLGANG_KATEGORIER.items():
        tillgang, ack, kostnad = kategori["konton"]
        assert ack == tillgang + 9, f"{nyckel}: ack-konto ska vara {tillgang + 9}"
        if nyckel == "byggnader":
            assert kostnad == 7821
        else:
            assert 7830 <= kostnad <= 7839, f"{nyckel}: {kostnad} är inte ett 783x-konto"
