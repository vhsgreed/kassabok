"""Domain services: verifikation creation with balance enforcement, annulment.

Belopp hanteras i öre (heltal) internt; användarinmatning är kronor med punkt
eller komma som decimaltecken.
"""
from __future__ import annotations

import datetime as dt
import re
from decimal import Decimal, InvalidOperation

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import models

MOMS_SATSER = (25, 12, 6, 0)
# BAS 2025-momskonton. Nya bokningar genereras på 26xx:
#   utgående 2611 (25 %), 2621 (12 %), 2631 (6 %); ingående 2641.
# 1650 Momsfordran (BAS) läses fortfarande av momsrapporten så att äldre
# bokningar inte försvinner, men genereras aldrig mer.
# 1630 är BAS "Avräkning för skatter och avgifter" (skattekontot) — INTE moms.
# 1660 (fordringar hos koncernföretag) och 1690 (tecknat ej inbetalt aktiekapital)
# är INTE momskonton i BAS och behandlas därför inte som moms.
UTGAENDE_MOMS_KONTO = {25: 2611, 12: 2621, 6: 2631}
INGAENDE_MOMS_KONTO = 2641
LEGACY_MOMS_KONTON = {1650}
MOMS_KONTON = set(range(2610, 2650)) | {2650} | LEGACY_MOMS_KONTON


class ValidationError(Exception):
    pass


_BELOPP_RE = re.compile(r"^\d{1,11}(\.\d{1,2})?$")
MAX_ORE = 9_999_999_999  # 99 999 999,99 kr per rad


def till_ore(val, field: str, allow_zero: bool = False) -> int:
    s = str(val or "0").strip().replace(" ", "").replace("\u00a0", "").replace(",", ".")
    if not _BELOPP_RE.match(s):
        raise ValidationError(f"Ogiltigt belopp: {field}")
    try:
        d = Decimal(s)
    except (InvalidOperation, ValueError) as err:
        raise ValidationError(f"Ogiltigt belopp: {field}") from err
    if not d.is_finite():
        raise ValidationError(f"Ogiltigt belopp: {field}")
    ore = int((d * 100).quantize(Decimal("1")))
    if ore < 0:
        raise ValidationError(f"{field} får inte vara negativt")
    if ore > MAX_ORE:
        raise ValidationError(f"{field} över beloppsgränsen")
    if not allow_zero and ore == 0:
        raise ValidationError(f"{field} saknas")
    return ore


def se_kronor(ore: int) -> str:
    """sv-SE: 12345 öre -> '123,45'."""
    return f"{ore // 100},{ore % 100:02d}"


def _next_nummer(db: Session, org_id: int, year: int) -> int:
    last = db.scalar(
        select(func.max(models.Verifikation.nummer)).where(
            models.Verifikation.organization_id == org_id,
            models.Verifikation.year == year,
        )
    )
    return (last or 0) + 1


def expand_moms(db: Session, rader: list[dict], org_id: int | None = None) -> list[dict]:
    """Brutto-toggle: rad med brutto=True + momssats delas i netto (på kontot)
    + genererad momsrad (2641 ingående / 2611-2631 utgående per sats).
    Rader utan brutto passeras oförändrade. Allt i öre, heltalsmatematik."""
    ut: list[dict] = []
    for i, r in enumerate(rader, start=1):
        if not r.get("brutto"):
            ut.append(r)
            continue
        try:
            kn = int(r["konto_nummer"])
        except (TypeError, ValueError) as err:
            raise ValidationError(f"Rad {i}: konto saknas") from err
        sats = r.get("moms_sats")
        try:
            sats = int(sats) if sats not in (None, "") else None
        except (TypeError, ValueError):
            sats = None  # "0.5", "1e3", "abc" → faller i valideringen nedan
        if sats not in MOMS_SATSER:
            raise ValidationError(f"Rad {i}: brutto kräver giltig momssats (25/12/6/0)")
        debet_ore = till_ore(r.get("debet"), f"Rad {i} debet", allow_zero=True)
        kredit_ore = till_ore(r.get("kredit"), f"Rad {i} kredit", allow_zero=True)
        brutto = debet_ore or kredit_ore
        if brutto <= 0:
            raise ValidationError(f"Rad {i}: bruttobelopp saknas")
        if debet_ore > 0 and kredit_ore > 0:
            raise ValidationError(f"Rad {i}: ange endast debet eller kredit")
        netto = brutto * 100 // (100 + sats)
        moms = brutto - netto
        # synliga_konton: en uppslagning utan filtret avslöjade (via olika
        # felmeddelanden) vilka kontonummer andra organisationer lagt upp
        from .db import synliga_konton
        q = select(models.Konto).where(models.Konto.nummer == kn)
        if org_id is not None:
            q = q.where(synliga_konton(org_id))
        konto = db.scalar(q)
        if konto is None:
            raise ValidationError(f"Rad {i}: okänt konto {kn}")
        if konto.klass == 3:
            moms_konto = UTGAENDE_MOMS_KONTO.get(sats, 2611)  # utgående moms per sats
        else:
            moms_konto = INGAENDE_MOMS_KONTO  # ingående moms (varor och tjänster)
        netto_rad = dict(r)
        netto_rad["debet"] = (netto / 100) if debet_ore else ""
        netto_rad["kredit"] = (netto / 100) if kredit_ore else ""
        netto_rad["brutto"] = False
        ut.append(netto_rad)
        if moms == 0:
            continue  # sats 0 (t.ex. omvänd skattskyldighet): ingen momsrad
        moms_rad = {
            "konto_nummer": moms_konto,
            "debet": (moms / 100) if debet_ore else None,
            "kredit": (moms / 100) if kredit_ore else None,
            "moms_sats": sats,
            "genererad": True,
        }
        ut.append(moms_rad)
    return ut


def create_verifikation(
    db: Session,
    org_id: int,
    datum: dt.date,
    text: str,
    rader: list[dict],
) -> models.Verifikation:
    """rader: [{konto_nummer, debet, kredit, moms_sats?}] — tvingar debet == kredit."""
    if not text or not text.strip():
        raise ValidationError("Beskrivning saknas")
    _krav_oppspet_ar(db, org_id, datum)
    if not rader:
        raise ValidationError("Verifikation saknar rader")

    konto_nums: set[int] = set()
    rader_objs: list[models.VerifikationsRad] = []
    total_debet = 0
    total_kredit = 0
    for i, r in enumerate(rader, start=1):
        try:
            kn = int(r["konto_nummer"])
        except (TypeError, ValueError) as err:
            raise ValidationError(f"Rad {i}: konto saknas") from err
        konto_nums.add(kn)
        debet = till_ore(r.get("debet"), f"Rad {i} debet", allow_zero=True)
        kredit = till_ore(r.get("kredit"), f"Rad {i} kredit", allow_zero=True)
        if debet > 0 and kredit > 0:
            raise ValidationError(f"Rad {i}: ange endast debet eller kredit")
        if debet == 0 and kredit == 0:
            raise ValidationError(f"Rad {i}: belopp saknas")
        moms = r.get("moms_sats")
        if moms not in (None, ""):
            moms = int(moms)
            if moms not in MOMS_SATSER:
                raise ValidationError(f"Rad {i}: ogiltig momssats {moms}")
        else:
            moms = None
        total_debet += debet
        total_kredit += kredit
        rader_objs.append(
            models.VerifikationsRad(konto_nummer=kn, debet_ore=debet, kredit_ore=kredit, moms_sats=moms)
        )

    giltiga = {
        n
        for (n,) in db.execute(
            select(models.Konto.nummer).where(
                models.Konto.nummer.in_(konto_nums),
                # egna konton är privata per organisation
                (models.Konto.organization_id.is_(None)) | (models.Konto.organization_id == org_id),
            )
        ).all()
    }
    saknas = konto_nums - giltiga
    if saknas:
        raise ValidationError("Okänt konto: " + ", ".join(str(n) for n in sorted(saknas)))

    # säkerhetsregel: momssats endast där moms är meningsfull —
    # kostnads-/intäktkonton (3xxx-8xxx), tillgångsförvärv (anläggningstillgångar
    # 11xx-13xx och lager 14xx, t.ex. inköp av inventarier med moms) och
    # momskontona själva (genererade momsrader bär sats för momsrapporten).
    # Bank/kassa/fordringar/skulder/eget kapital med moms är ett användarfel.
    def _moms_tillaten(kn: int) -> bool:
        return kn in MOMS_KONTON or 3000 <= kn <= 8999 or 1100 <= kn <= 1499
    for kn in sorted(konto_nums):
        if _moms_tillaten(kn):
            continue
        for r in rader_objs:
            if r.konto_nummer == kn and r.moms_sats is not None:
                raise ValidationError(
                    f"Rad med konto {kn} kan inte ha momssats — moms hör hemma på "
                    f"kostnads-/intäktkonton (3xxx-8xxx). Momsraden genereras automatiskt."
                )

    if total_debet != total_kredit:
        raise ValidationError(
            f"Verifikationen balanserar inte: debet {se_kronor(total_debet)} != kredit {se_kronor(total_kredit)}"
        )
    if total_debet == 0:
        raise ValidationError("Verifikationens summa får inte vara noll")

    ver = models.Verifikation(
        organization_id=org_id,
        year=datum.year,
        nummer=_next_nummer(db, org_id, datum.year),
        datum=datum,
        text=text.strip(),
        rader=rader_objs,
        # vem som bokförde: satt av require_login (None i skript och tester)
        skapad_av_id=db.info.get("user_id"),
    )
    db.add(ver)
    db.flush()
    from .logg import logga
    logga(db, "verifikation_skapad", org_id, objekt=("verifikation", ver.id),
          text=f"{ver.nummer}/{ver.year} {ver.datum.isoformat()} {se_kronor(total_debet)} kr: {ver.text[:120]}")
    db.commit()
    return ver


KASSA_KONTON = (1910, 1930, 1940)  # kassa, plusgiro/bankgiro, bank


def bokforda(db: Session, org_id: int) -> list[models.Verifikation]:
    """Alla ej annullerade verifikationer för organisationen."""
    return list(db.scalars(
        select(models.Verifikation).where(
            models.Verifikation.organization_id == org_id,
            models.Verifikation.annulled_by_id.is_(None),
        )
    ).all())


def konto_saldon(db: Session, org_id: int, ar: int | None = None,
                 till_ar: int | None = None) -> dict[int, int]:
    """Saldo (debet minus kredit) per kontonummer i öre, exkl. annullerade; noll-saldon tas bort.

    ar=None: alla år. ar=2026: endast verifikationer datum 2026.
    till_ar=2026: kumulativt genom och med 2026 (för balansförändringar).
    """
    saldon: dict[int, int] = {}
    for ver in bokforda(db, org_id):
        if ar is not None and ver.datum.year != ar:
            continue
        if till_ar is not None and ver.datum.year > till_ar:
            continue
        for r in ver.rader:
            saldon[r.konto_nummer] = saldon.get(r.konto_nummer, 0) + r.debet_ore - r.kredit_ore
    return {k: v for k, v in saldon.items() if v}


BALANS_GRUPPER = [
    ("Anläggningstillgångar", "tillgang", 1000, 1399),
    ("Omsättningstillgångar", "tillgang", 1400, 1999),
    ("Eget kapital", "skuld", 2000, 2099),
    ("Obeskattade reserver", "skuld", 2100, 2199),
    ("Avsättningar", "skuld", 2200, 2299),
    ("Långfristiga skulder", "skuld", 2300, 2399),
    ("Kortfristiga skulder", "skuld", 2400, 2999),
]


def balansrakning(db: Session, org_id: int, ar: int) -> dict:
    """Balansräkning per 31/12 för året, med ingående balans (IB), årets
    förändring och utgående balans (UB) per konto.

    Balanskontona förs vidare mellan åren: IB = UB föregående år (kumulativt
    över alla tidigare verifikationer). Resultat som ännu inte bokförts mot
    eget kapital (år utan bokslut) visas som egna rader så att balansräkningen
    alltid går ihop och det syns vad som återstår.

    Belopp i öre. Tillgångar debet positivt, eget kapital/skulder kredit positivt."""
    ib = konto_saldon(db, org_id, till_ar=ar - 1)
    ub = konto_saldon(db, org_id, till_ar=ar)
    konton = sorted(kn for kn in set(ib) | set(ub) if 1000 <= kn <= 2999)
    namn = {k.nummer: k.namn for k in db.scalars(
        select(models.Konto).where(models.Konto.nummer.in_(konton or [0])))}
    grupper = []
    for rubrik, sida, fr, till in BALANS_GRUPPER:
        tecken = 1 if sida == "tillgang" else -1
        rader = [{"konto": kn, "namn": namn.get(kn, str(kn)),
                  "ib": tecken * ib.get(kn, 0), "ub": tecken * ub.get(kn, 0),
                  "forandring": tecken * (ub.get(kn, 0) - ib.get(kn, 0))}
                 for kn in konton if fr <= kn <= till]
        if rader:
            grupper.append({"rubrik": rubrik, "sida": sida, "rader": rader,
                            "ib": sum(r["ib"] for r in rader), "ub": sum(r["ub"] for r in rader)})
    # ej bokförda resultat: summan av alla resultatkonton (inkl. 8999) med omvänt tecken
    tidigare = -sum(s for kn, s in ib.items() if kn >= 3000)
    totalt = -sum(s for kn, s in ub.items() if kn >= 3000)
    arets = totalt - tidigare
    summa_tillgangar = sum(g["ub"] for g in grupper if g["sida"] == "tillgang")
    summa_skulder = sum(g["ub"] for g in grupper if g["sida"] == "skuld")
    ib_tillgangar = sum(g["ib"] for g in grupper if g["sida"] == "tillgang")
    ib_skulder = sum(g["ib"] for g in grupper if g["sida"] == "skuld") + tidigare
    return {
        "ar": ar,
        "grupper": grupper,
        "tillgangar": [g for g in grupper if g["sida"] == "tillgang"],
        "skulder": [g for g in grupper if g["sida"] == "skuld"],
        "summa_tillgangar": summa_tillgangar,
        "ib_tillgangar": ib_tillgangar,
        "ej_bokfort_tidigare": tidigare,
        "ej_bokfort_arets": arets,
        "summa_ek_skulder": summa_skulder + totalt,
        "ib_ek_skulder": ib_skulder,
        "balanserar": summa_tillgangar == summa_skulder + totalt,
    }


def konto_historik(db: Session, org_id: int, ar: int | None = None,
                   konto_nummer: int | None = None) -> dict[int, dict]:
    """Kontoöversikt/huvudbok: alla konton som har bokförts på, med varje rad
    i datumordning och löpande saldo (öre, debet positivt).

    Annullerade verifikationer och deras motverifikationer tas med (markerade)
    för spårbarhetens skull; de tar ut varandra, så slutsaldot blir detsamma
    som i konto_saldon().

    ar=None: alla år. konto_nummer: bara det kontot.
    Returnerar {konto: {"rader": [...], "debet": ö, "kredit": ö, "saldo": ö}}.
    """
    q = select(models.Verifikation).where(models.Verifikation.organization_id == org_id)
    if ar is not None:
        q = q.where(models.Verifikation.year == ar)
    vers = sorted(db.scalars(q).all(), key=lambda v: (v.datum, v.year, v.nummer))
    ut: dict[int, dict] = {}
    if ar is not None:
        # balanskonton (1xxx-2xxx) börjar året på ingående balans = UB föregående år
        for kn, s in konto_saldon(db, org_id, till_ar=ar - 1).items():
            if 1000 <= kn <= 2999 and (konto_nummer is None or kn == konto_nummer):
                ut[kn] = {"rader": [], "debet": 0, "kredit": 0, "saldo": s, "ib": s}
    for v in vers:
        annullerad = v.annulled_by_id is not None
        for r in v.rader:
            if konto_nummer is not None and r.konto_nummer != konto_nummer:
                continue
            k = ut.setdefault(r.konto_nummer, {"rader": [], "debet": 0, "kredit": 0, "saldo": 0, "ib": None})
            k["debet"] += r.debet_ore
            k["kredit"] += r.kredit_ore
            k["saldo"] += r.debet_ore - r.kredit_ore
            k["rader"].append({"ver": v, "debet": r.debet_ore, "kredit": r.kredit_ore,
                               "moms_sats": r.moms_sats, "saldo": k["saldo"], "annullerad": annullerad})
    return dict(sorted(ut.items()))


# BAS 8990-8999 "Årets resultat": dispositionskonton. Bokslutsverifikationen
# (debet 8999 / kredit eget kapital) nollställer resultatet i huvudboken, men
# ska inte påverka resultaträkningens rader — den visas separat som "disponerat".
DISPOSITION_KONTON = range(8990, 10000)


def resultatrapport(db: Session, org_id: int, ar: int | None = None) -> dict:
    """Resultaträkning: intäkter (3xxx, 8xxx kredit) och kostnader (4xxx-7xxx debet).

    8990-8999 (årets resultat, bokslutsdisposition) räknas inte in i resultatet;
    'disponerat' = belopp som bokförts mot eget kapital, 'ej_bokfort' = resten."""
    saldon = konto_saldon(db, org_id, ar)
    intakter, kostnader = [], []
    disponerat = sum(s for kn, s in saldon.items() if kn in DISPOSITION_KONTON)
    for kn, saldo in sorted(saldon.items()):
        if kn in DISPOSITION_KONTON:
            continue
        konto = db.get(models.Konto, kn)
        klass = konto.klass if konto else kn // 1000
        namn = konto.namn if konto else str(kn)
        if klass in (3, 8):
            intakter.append((kn, namn, -saldo))  # intäkt = kredit-saldo positivt
        elif 4 <= klass <= 7:
            kostnader.append((kn, namn, saldo))
    summa_intakter = sum(s for _, _, s in intakter)
    summa_kostnader = sum(s for _, _, s in kostnader)
    return {
        "intakter": intakter,
        "kostnader": kostnader,
        "summa_intakter": summa_intakter,
        "summa_kostnader": summa_kostnader,
        "resultat": summa_intakter - summa_kostnader,
        "disponerat": disponerat,
        "ej_bokfort": summa_intakter - summa_kostnader - disponerat,
    }


def balansrapport(db: Session, org_id: int, ar: int | None = None) -> dict:
    """Balansräkning: tillgångar (1xxx debet-saldo) och skulder/eget kapital (2xxx kredit-saldo)."""
    saldon = konto_saldon(db, org_id, ar)
    tillgangar, skulder = [], []
    for kn, saldo in sorted(saldon.items()):
        konto = db.get(models.Konto, kn)
        klass = konto.klass if konto else kn // 1000
        namn = konto.namn if konto else str(kn)
        if klass == 1:
            tillgangar.append((kn, namn, saldo))
        elif klass == 2:
            skulder.append((kn, namn, -saldo))
    return {
        "tillgangar": tillgangar,
        "skulder": skulder,
        "summa_tillgangar": sum(s for _, _, s in tillgangar),
        "summa_skulder": sum(s for _, _, s in skulder),
    }


def kassaflode(db: Session, org_id: int, ar: int | None = None) -> tuple[list[dict], int]:
    """Kassa/bank-rörelser kronologiskt med löpande saldo (öre). Returns (rows, slut_saldo)."""
    ver = sorted(bokforda(db, org_id), key=lambda v: (v.datum, v.nummer))
    rows: list[dict] = []
    # löpande saldo börjar på ingående balans (UB föregående år) när ett år anges
    saldo = (sum(s for kn, s in konto_saldon(db, org_id, till_ar=ar - 1).items() if kn in KASSA_KONTON)
             if ar is not None else 0)
    for v in ver:
        if ar is not None and v.datum.year != ar:
            continue
        for r in v.rader:
            if r.konto_nummer in KASSA_KONTON:
                delta = r.debet_ore - r.kredit_ore
                saldo += delta
                rows.append(
                    {
                        "ver": v,
                        "konto_nummer": r.konto_nummer,
                        "in": r.debet_ore,
                        "ut": r.kredit_ore,
                        "saldo": saldo,
                    }
                )
    return rows, saldo


MOMS_INGAENDE_KONTON = tuple(range(2640, 2650)) + (1650,)
MOMS_UTGAENDE_KONTON = tuple(range(2610, 2640))
_SATS_FRAN_KONTO = {2611: 25, 2612: 25, 2613: 25, 2614: 25, 2615: 25, 2616: 25,
                    2621: 12, 2622: 12, 2623: 12, 2624: 12, 2625: 12, 2626: 12,
                    2631: 6, 2632: 6, 2633: 6, 2634: 6, 2635: 6, 2636: 6}


def momsrapport(db: Session, org_id: int, ar: int | None = None,
                fran: dt.date | None = None, till: dt.date | None = None) -> dict:
    """Moms per år (eller period fran–till inom året): ingående/utgående per
    momssats + belopp att betala/återfå (öre)."""
    ar = ar or dt.date.today().year
    ingaende: dict[int, int] = {}
    utgaende: dict[int, int] = {}
    redovisningar = momsredovisning_ids(db, org_id)
    for ver in bokforda(db, org_id):
        if ver.year != ar or ver.id in redovisningar:
            continue  # redovisningsverifikationen nollställer bara kontona
        if fran is not None and ver.datum < fran:
            continue
        if till is not None and ver.datum > till:
            continue
        for r in ver.rader:
            if r.konto_nummer in MOMS_INGAENDE_KONTON:
                sats = r.moms_sats if r.moms_sats in MOMS_SATSER else 25
                ingaende[sats] = ingaende.get(sats, 0) + r.debet_ore - r.kredit_ore
            elif r.konto_nummer in MOMS_UTGAENDE_KONTON:
                sats = r.moms_sats if r.moms_sats in MOMS_SATSER else _SATS_FRAN_KONTO.get(r.konto_nummer, 25)
                utgaende[sats] = utgaende.get(sats, 0) + r.kredit_ore - r.debet_ore
    return {
        "ar": ar,
        "ingaende": sorted(ingaende.items()),
        "utgaende": sorted(utgaende.items()),
        "summa_ingaende": sum(ingaende.values()),
        "summa_utgaende": sum(utgaende.values()),
        "att_betala": sum(utgaende.values()) - sum(ingaende.values()),
    }


# ---------- momsredovisning (momsdeklaration) ----------
REDOVISNINGSKONTO_MOMS = 2650
ALLA_MOMS_KONTON = set(MOMS_INGAENDE_KONTON) | set(MOMS_UTGAENDE_KONTON)


def momsredovisning_ids(db: Session, org_id: int) -> set[int]:
    return set(db.scalars(select(models.MomsRedovisning.verifikation_id).where(
        models.MomsRedovisning.organization_id == org_id)))


def moms_kvar_att_redovisa(db: Session, org_id: int, fran: dt.date, till: dt.date) -> dict[int, int]:
    """Saldo per momskonto för perioden, inklusive tidigare redovisningar (öre, debet +).
    Tomt = allt redovisat."""
    saldon: dict[int, int] = {}
    for ver in bokforda(db, org_id):
        if fran <= ver.datum <= till:
            for r in ver.rader:
                if r.konto_nummer in ALLA_MOMS_KONTON:
                    saldon[r.konto_nummer] = saldon.get(r.konto_nummer, 0) + r.debet_ore - r.kredit_ore
    return {k: v for k, v in sorted(saldon.items()) if v}


def momsdeklaration(db: Session, org_id: int, fran: dt.date, till: dt.date) -> dict:
    """Underlag till Skatteverkets momsdeklaration för perioden (öre).

    Ruta 05 beräknas som nettoförsäljning (klass 3) i verifikationer som har
    utgående moms; kontrollera den mot fakturorna."""
    ruta = {"05": 0, "10": 0, "11": 0, "12": 0, "ovrig_utgaende": 0, "48": 0}
    redovisningar = momsredovisning_ids(db, org_id)
    for ver in bokforda(db, org_id):
        if not (fran <= ver.datum <= till) or ver.id in redovisningar:
            continue
        har_utgaende = any(r.konto_nummer in MOMS_UTGAENDE_KONTON for r in ver.rader)
        for r in ver.rader:
            k, netto_kredit = r.konto_nummer, r.kredit_ore - r.debet_ore
            if har_utgaende and 3000 <= k <= 3999:
                ruta["05"] += netto_kredit
            if k in MOMS_INGAENDE_KONTON:
                ruta["48"] -= netto_kredit
            elif k in MOMS_UTGAENDE_KONTON:
                sats = r.moms_sats if r.moms_sats in (25, 12, 6) else _SATS_FRAN_KONTO.get(k)
                if k in (2611, 2621, 2631) or (k not in _SATS_FRAN_KONTO and sats):
                    ruta[{25: "10", 12: "11", 6: "12"}.get(sats or 25, "10")] += netto_kredit
                else:
                    ruta["ovrig_utgaende"] += netto_kredit
    ruta["49"] = ruta["10"] + ruta["11"] + ruta["12"] + ruta["ovrig_utgaende"] - ruta["48"]
    return ruta


def bokfor_momsredovisning(db: Session, org_id: int, fran: dt.date, till: dt.date) -> models.Verifikation:
    """Flytta periodens momssaldon till 2650 Redovisningskonto för moms, per periodens sista dag.

    Bokför bara det som är kvar, så den kan köras igen efter sena bokningar."""
    kvar = moms_kvar_att_redovisa(db, org_id, fran, till)
    if not kvar:
        raise ValidationError("Det finns ingen moms kvar att redovisa för perioden")
    rader, netto = [], 0
    for konto, saldo in kvar.items():
        netto += saldo
        rader.append({"konto_nummer": str(konto), "debet": _kr(-saldo) if saldo < 0 else "",
                      "kredit": _kr(saldo) if saldo > 0 else ""})
    # netto > 0: mer ingående än utgående -> fordran på Skatteverket (debet 2650)
    rader.append({"konto_nummer": str(REDOVISNINGSKONTO_MOMS), "debet": _kr(netto) if netto > 0 else "",
                  "kredit": _kr(-netto) if netto < 0 else ""})
    ver = create_verifikation(db, org_id, till, f"Momsredovisning {fran} – {till}", rader)
    db.add(models.MomsRedovisning(organization_id=org_id, fran=fran, till=till, verifikation=ver))
    db.commit()
    return ver


def moms_redovisningskonto_saldo(db: Session, org_id: int) -> int:
    """Saldo på 2650 (öre, kredit positivt = moms att betala)."""
    return -konto_saldon(db, org_id).get(REDOVISNINGSKONTO_MOMS, 0)


def bokfor_momsbetalning(db: Session, org_id: int, datum: dt.date, konto: int,
                         belopp_ore: int | None = None) -> models.Verifikation:
    """Betalning/återbetalning av moms: 2650 mot bank (1930) eller skattekontot (1630)."""
    if konto not in (1630, 1930, 1910, 1940):
        raise ValidationError("Välj skattekontot (1630) eller ett bankkonto")
    saldo = moms_redovisningskonto_saldo(db, org_id)
    belopp = saldo if belopp_ore is None else (belopp_ore if saldo >= 0 else -belopp_ore)
    if belopp == 0:
        raise ValidationError("Redovisningskontot för moms (2650) har inget saldo")
    b = _kr(abs(belopp))
    if belopp > 0:  # skuld: betala
        rader = [{"konto_nummer": "2650", "debet": b}, {"konto_nummer": str(konto), "kredit": b}]
        text = "Betalning av moms"
    else:           # fordran: återbetalning
        rader = [{"konto_nummer": str(konto), "debet": b}, {"konto_nummer": "2650", "kredit": b}]
        text = "Momsåterbetalning"
    return create_verifikation(db, org_id, datum, text, rader)


def momsperioder_status(db: Session, org_id: int, perioder: list[dict]) -> list[dict]:
    """Status per period: 'tom' | 'ej' (ej redovisad) | 'redovisad' | 'andrad' (bokfört efter redovisning)."""
    red = list(db.scalars(select(models.MomsRedovisning).where(models.MomsRedovisning.organization_id == org_id)))
    ut = []
    for p in perioder:
        underlag = momsdeklaration(db, org_id, p["fran"], p["till"])
        kvar = moms_kvar_att_redovisa(db, org_id, p["fran"], p["till"])
        har_red = [r for r in red if r.fran == p["fran"] and r.till == p["till"]
                   and r.verifikation.annulled_by_id is None]
        if har_red:
            status = "andrad" if kvar else "redovisad"
        else:
            status = "ej" if kvar else "tom"
        ut.append({**p, "underlag": underlag, "kvar": kvar, "status": status, "redovisningar": har_red})
    return ut


def _sie(s: str) -> str:
    """SIE-sträng: citattecken och kontrolltecken bort."""
    return str(s).replace('"', "'").replace("\n", " ").replace("\r", " ").strip()[:80]


def sie4_export(db: Session, org, ar: int) -> str:
    """SIE4-text för bokföringsår. IB antas 0 (första året; föregående års UB ingår ej)."""
    ver = sorted((v for v in bokforda(db, org.id) if v.year == ar), key=lambda v: (v.datum, v.nummer))
    L = [
        "#FLAGGA 0",
        "#PROGRAM bokfor 0.2.0",
        "#FORMAT PC8",
        f"#GEN {dt.date.today():%Y%m%d} \"bokfor\"",
        "#SIETYP 4",
        f"#FNR \"{org.id}\"",
        f"#ORGNR \"{_sie(org.orgnr or '')}\"",
        f"#NAMN \"{_sie(org.name or '')}\"",
        '#KPTYP "EUBAS97"',
        f"#RAR 0 {ar}0101 {ar}1231",
    ]
    saldon: dict[int, int] = {}
    for v in ver:
        for r in v.rader:
            saldon[r.konto_nummer] = saldon.get(r.konto_nummer, 0) + r.debet_ore - r.kredit_ore
    konto_namn = {k.nummer: k.namn for k in db.scalars(select(models.Konto)).all()}
    for kn in sorted(saldon):
        L.append(f'#KONTO {kn} "{_sie(konto_namn.get(kn, str(kn)))}"')
    for v in ver:
        L.append(f'#VER "A" {v.nummer} {v.datum:%Y%m%d} "{_sie(v.text)}" {v.datum:%Y%m%d}')
        for r in v.rader:
            belopp = r.debet_ore - r.kredit_ore
            L.append(f"#TRANS {r.konto_nummer} {{}} {belopp}")
    L.append("#UB")
    L.append("")
    return "\n".join(L)


def annulera(db: Session, ver: models.Verifikation, datum: dt.date | None = None) -> models.Verifikation:
    """Annulering = ny motverifikation (spegelvända rader) länkad via annulled_by_id."""
    if ver.annulled_by_id is not None:
        raise ValidationError("Verifikationen är redan annullerad")
    _krav_oppspet_ar(db, ver.organization_id, datum or dt.date.today())
    _krav_oppspet_ar(db, ver.organization_id, ver.datum)
    # avskrivningsverifikationer bär tillstånd på tillgången (avskrivet_ore/
    # avskrivet_tom_ar) — rulla tillbaka så avskrivningen kan göras om
    if ver.text.startswith("Avskrivningar "):
        # avskrivningsverifikationer bär tillstånd på tillgångarna: backa varje
        # tillgång som bokförts t.o.m. det året med just det årets planbelopp
        # (flera tillgångar kan dela ack-konto, så matcha inte på konto)
        ar_v = ver.datum.year
        for tg in db.scalars(select(models.Anlaggningstillgang).where(
                models.Anlaggningstillgang.organization_id == ver.organization_id,
                models.Anlaggningstillgang.avskrivet_tom_ar == ar_v)).all():
            belopp = next((p["belopp"] for p in avskrivningsplan(tg) if p["ar"] == ar_v), 0)
            tg.avskrivet_ore = max(0, tg.avskrivet_ore - belopp)
            tg.avskrivet_tom_ar = ar_v - 1 if tg.avskrivet_ore > 0 else None
    d = datum or dt.date.today()
    mot = models.Verifikation(
        organization_id=ver.organization_id,
        year=d.year,
        nummer=0,
        datum=d,
        text=f"Motverifikat till nr {ver.nummer}: {ver.text}",
        annulled_by_id=ver.id,
        rader=[
            models.VerifikationsRad(
                konto_nummer=r.konto_nummer,
                debet_ore=r.kredit_ore,
                kredit_ore=r.debet_ore,
                moms_sats=r.moms_sats,
            )
            for r in ver.rader
        ],
    )
    mot.nummer = _next_nummer(db, ver.organization_id, d.year)
    mot.skapad_av_id = db.info.get("user_id")
    db.add(mot)
    db.flush()  # mot.id måste finnas innan originalet länkas
    ver.annulled_by_id = mot.id  # markera original som annullerad (båda riktningar)
    from .logg import logga
    logga(db, "verifikation_annullerad", ver.organization_id, objekt=("verifikation", ver.id),
          text=f"{ver.nummer}/{ver.year} annullerad av motverifikation {mot.nummer}/{mot.year}")
    db.commit()
    return mot


# ---------- periodisering (kap 3: interimsfordringar/interimsskulder) ----------
# BAS: 1790 Övriga förutbetalda kostnader och upplupna intäkter (tillgång),
# 2990 Övriga upplupna kostnader och förutbetalda intäkter (skuld),
# 2970 Förutbetalda intäkter (skuld).
# (Lärobokens 1445/2999/2099 är inte BAS-konton för detta: 1440 är produkter i
# arbete, 2999 är OBS-konto och 2099 är årets resultat.)
INTERIMSFORDRINGAR = 1790  # tillgång: upplupna intäkter + förutbetalda kostnader
INTERIMSSKULDER_UPPLUPNA_KOSTNADER = 2990  # skuld: upplupna, ännu ej betalda, kostnader
FORUTBETALDA_INTAKTER = 2970  # skuld: intäkter mottagna, ännu intjänade


def upplupen_kostnad(db: Session, org_id: int, datum: dt.date, kostnads_konto: int,
                     belopp, text: str = "Upplupen kostnad") -> models.Verifikation:
    """Kostnad som uppkommit men ej fakturerats (t.ex. boken övning 3.7: 14 000 kr annonser).

    Kontering: debet kostnadskonto, kredit 2990 Övriga upplupna kostnader (interimsskuld).
    """
    return create_verifikation(db, org_id, datum, text, [
        {"konto_nummer": str(kostnads_konto), "debet": _se_decimal(belopp), "kredit": ""},
        {"konto_nummer": str(INTERIMSSKULDER_UPPLUPNA_KOSTNADER), "debet": "", "kredit": _se_decimal(belopp)},
    ])


def upplupen_intakt(db: Session, org_id: int, datum: dt.date, intakts_konto: int,
                    belopp, text: str = "Upplupen intäkt") -> models.Verifikation:
    """Intäkt som intjänats men ej erhållits (bokens övning 3.8: upplupen ränta 3 600 kr).

    Kontering: debet 1790 Övriga förutbetalda kostnader och upplupna intäkter, kredit intäktskonto.
    """
    return create_verifikation(db, org_id, datum, text, [
        {"konto_nummer": str(INTERIMSFORDRINGAR), "debet": _se_decimal(belopp), "kredit": ""},
        {"konto_nummer": str(intakts_konto), "debet": "", "kredit": _se_decimal(belopp)},
    ])


def forutbetald_kostnad(db: Session, org_id: int, datum: dt.date, kostnads_konto: int,
                        belopp, text: str = "Förutbetald kostnad") -> models.Verifikation:
    """Betalad men ännu ej förbrukad kostnad. Debet 1790, kredit kostnadskonto (minskar årets kostnad)."""
    return create_verifikation(db, org_id, datum, text, [
        {"konto_nummer": str(INTERIMSFORDRINGAR), "debet": _se_decimal(belopp), "kredit": ""},
        {"konto_nummer": str(kostnads_konto), "debet": "", "kredit": _se_decimal(belopp)},
    ])


def forutbetald_intakt(db: Session, org_id: int, datum: dt.date, intakts_konto: int,
                       belopp, text: str = "Förutbetald intäkt") -> models.Verifikation:
    """Mottagen men ännu ej intjänad intäkt. Debet intäktskonto (minskar årets intäkt), kredit 2970."""
    return create_verifikation(db, org_id, datum, text, [
        {"konto_nummer": str(intakts_konto), "debet": _se_decimal(belopp), "kredit": ""},
        {"konto_nummer": str(FORUTBETALDA_INTAKTER), "debet": "", "kredit": _se_decimal(belopp)},
    ])


def aterfor_periodisering(db: Session, ver: models.Verifikation, datum: dt.date,
                          text: str | None = None) -> models.Verifikation:
    """Bokslutsnoteringen återförs året efter (bokens metod, t.ex. övning 3.7b/3.8b)."""
    rader = [{"konto_nummer": str(r.konto_nummer),
              "debet": f"{r.kredit_ore / 100:.2f}" if r.kredit_ore else "",
              "kredit": f"{r.debet_ore / 100:.2f}" if r.debet_ore else ""} for r in ver.rader]
    return create_verifikation(db, ver.organization_id, datum,
                               text or f"Återföring: {ver.text}", rader)


# ---------- periodiseringar i UI:t (BAS-konton, med återföring) ----------
# Läroboksfunktionerna ovan finns kvar för övningarna, men på BAS-konton.
# UI:t använder BAS-konton: 17xx förutbetalda kostnader/upplupna intäkter,
# 29xx upplupna kostnader/förutbetalda intäkter.
PERIODISERING_TYPER = {
    "forutbetald_kostnad": {
        "namn": "Förutbetald kostnad",
        "forklaring": "Betalt nu, men kostnaden hör till en senare period (t.ex. hyra eller försäkring i förskott).",
        "resultat": "kostnad", "balans_debet": True,
        "standard": 1790, "alternativ": [1710, 1730, 1790],
    },
    "upplupen_kostnad": {
        "namn": "Upplupen kostnad",
        "forklaring": "Kostnaden hör till perioden men fakturan har inte kommit (t.ex. el för december).",
        "resultat": "kostnad", "balans_debet": False,
        "standard": 2990, "alternativ": [2910, 2920, 2940, 2960, 2990],
    },
    "forutbetald_intakt": {
        "namn": "Förutbetald intäkt",
        "forklaring": "Betalt av kund nu, men intäkten hör till en senare period.",
        "resultat": "intakt", "balans_debet": False,
        "standard": 2970, "alternativ": [2970, 2990],
    },
    "upplupen_intakt": {
        "namn": "Upplupen intäkt",
        "forklaring": "Intäkten är intjänad men ännu inte fakturerad eller betald.",
        "resultat": "intakt", "balans_debet": True,
        "standard": 1790, "alternativ": [1790],
    },
}


def periodisering_rader(typ: str, resultat_konto: int, balans_konto: int, belopp_ore: int) -> list[dict]:
    """Konteringen för en periodisering (utan återföring)."""
    t = PERIODISERING_TYPER[typ]
    b = _kr(belopp_ore)
    balans = {"konto_nummer": str(balans_konto), "debet": b if t["balans_debet"] else "",
              "kredit": "" if t["balans_debet"] else b}
    resultat = {"konto_nummer": str(resultat_konto), "debet": "" if t["balans_debet"] else b,
                "kredit": b if t["balans_debet"] else ""}
    return [balans, resultat] if t["balans_debet"] else [resultat, balans]


def _spegla(ver: models.Verifikation) -> list[dict]:
    return [{"konto_nummer": str(r.konto_nummer),
             "debet": _kr(r.kredit_ore) if r.kredit_ore else "",
             "kredit": _kr(r.debet_ore) if r.debet_ore else ""} for r in ver.rader]


def skapa_periodisering(db: Session, org_id: int, typ: str, datum: dt.date, resultat_konto: int,
                        balans_konto: int, belopp_ore: int, text: str,
                        aterfor_datum: dt.date | None = None) -> models.Periodisering:
    """Bokför en periodisering, och (valfritt) återföringen direkt med sitt datum."""
    if typ not in PERIODISERING_TYPER:
        raise ValidationError("Välj typ av periodisering")
    t = PERIODISERING_TYPER[typ]
    if t["resultat"] == "kostnad" and not 4000 <= resultat_konto <= 7999:
        raise ValidationError("Kostnadskontot ska vara ett konto i klass 4–7")
    if t["resultat"] == "intakt" and not 3000 <= resultat_konto <= 3999:
        raise ValidationError("Intäktskontot ska vara ett konto i klass 3")
    forvantad = "17" if t["balans_debet"] else "29"
    if not str(balans_konto).startswith(forvantad):
        raise ValidationError(f"Balanskontot ska vara ett {forvantad}xx-konto")
    if belopp_ore <= 0:
        raise ValidationError("Beloppet måste vara större än noll")
    if not text.strip():
        raise ValidationError("Beskrivning saknas")
    if aterfor_datum is not None and aterfor_datum <= datum:
        raise ValidationError("Återföringen måste ligga efter periodiseringens datum")
    if aterfor_datum is not None:
        _krav_oppspet_ar(db, org_id, aterfor_datum)  # kontrollera innan något bokförs
    ver = create_verifikation(db, org_id, datum, f"Periodisering: {text.strip()} ({t['namn'].lower()})",
                              periodisering_rader(typ, resultat_konto, balans_konto, belopp_ore))
    per = models.Periodisering(organization_id=org_id, typ=typ, datum=datum, text=text.strip(),
                               belopp_ore=belopp_ore, resultat_konto=resultat_konto,
                               balans_konto=balans_konto, verifikation=ver)
    db.add(per)
    db.commit()
    if aterfor_datum is not None:
        aterfor_periodisering_post(db, per, aterfor_datum)
    return per


def periodisering_status(per: models.Periodisering) -> str:
    """'annullerad' | 'aterford' | 'aktiv' (härlett ur verifikationerna)."""
    if per.verifikation.annulled_by_id is not None:
        return "annullerad"
    if per.aterforing is not None and per.aterforing.annulled_by_id is None:
        return "aterford"
    return "aktiv"


def aterfor_periodisering_post(db: Session, per: models.Periodisering, datum: dt.date) -> models.Verifikation:
    """Återför en periodisering: spegelvänd verifikation, normalt första dagen i nästa period."""
    status = periodisering_status(per)
    if status == "annullerad":
        raise ValidationError("Periodiseringen är annullerad och kan inte återföras")
    if status == "aterford":
        raise ValidationError("Periodiseringen är redan återförd")
    if datum <= per.datum:
        raise ValidationError("Återföringen måste ligga efter periodiseringens datum")
    ver = create_verifikation(db, per.organization_id, datum, f"Återföring periodisering: {per.text}",
                              _spegla(per.verifikation))
    per.aterforing = ver  # relationen (inte bara id:t) så att statusen stämmer direkt
    db.commit()
    return ver


def periodiseringar(db: Session, org_id: int, ar: int | None = None) -> list[models.Periodisering]:
    q = select(models.Periodisering).where(models.Periodisering.organization_id == org_id)
    if ar is not None:
        q = q.where(models.Periodisering.datum >= dt.date(ar, 1, 1), models.Periodisering.datum <= dt.date(ar, 12, 31))
    return list(db.scalars(q.order_by(models.Periodisering.datum.desc(), models.Periodisering.id.desc())))


def forfallna_periodiseringar(db: Session, org_id: int, per_datum: dt.date) -> list[models.Periodisering]:
    """Aktiva periodiseringar daterade före per_datum som inte återförts."""
    return [p for p in periodiseringar(db, org_id) if p.datum < per_datum and periodisering_status(p) == "aktiv"]


# ---------- avskrivningar (kap 3, bild 3:6 + lösning 2.6) ----------
def avskrivning_for_ar(tillgang: models.Anlaggningstillgang, ar: int) -> int:
    """Linjär helårsavskrivning (öre) på totalt anskaffningsvärde, bokens metod:
    nyförvärv räknas med på hela året (bild 3:6: 500+800 tkr / 5 år = 260 tkr år 2).

    Kappas mot anskaffningsvärdet; 0 före inköpsår eller när helt avskriven.
    """
    if ar < tillgang.anskaffad.year or ar == (tillgang.avskrivet_tom_ar or 0):
        return 0
    arsbelopp = tillgang.anskaffningsvarde_ore * 12 // tillgang.livstid_manader
    if tillgang.proportionell and ar == tillgang.anskaffad.year:
        # första året: från och med anskaffningsmånaden
        arsbelopp = tillgang.anskaffningsvarde_ore * (13 - tillgang.anskaffad.month) // tillgang.livstid_manader
    kvar = tillgang.anskaffningsvarde_ore - tillgang.avskrivet_ore
    return max(0, min(arsbelopp, kvar))


def bokfor_avskrivningar(db: Session, org_id: int, ar: int,
                         datum: dt.date | None = None) -> models.Verifikation | None:
    """Bokslutsverifikation: debet avskrivningskonto, kredit ack-konto, per tillgång.

    Idempotent per (org, år). None om inga avskrivningar föreligger.
    """
    tillganger = db.scalars(select(models.Anlaggningstillgang).where(
        models.Anlaggningstillgang.organization_id == org_id)).all()
    datum = datum or dt.date(ar, 12, 31)
    rader: list[dict] = []
    berorda: list[tuple[models.Anlaggningstillgang, int]] = []
    for tg in tillganger:
        belopp = avskrivning_for_ar(tg, ar)
        if belopp:
            rader.append({"konto_nummer": str(tg.avskrivningskonto_nummer),
                          "debet": f"{belopp / 100:.2f}", "kredit": ""})
            rader.append({"konto_nummer": str(tg.ack_konto_nummer),
                          "debet": "", "kredit": f"{belopp / 100:.2f}"})
            berorda.append((tg, belopp))
    if not rader:
        return None
    ver = create_verifikation(db, org_id, datum, f"Avskrivningar {ar}", rader)
    for tg, belopp in berorda:
        tg.avskrivet_ore += belopp
        tg.avskrivet_tom_ar = ar
    db.commit()
    return ver


# ---------- anläggningstillgångar i UI:t ----------
# (tillgångskonto, ack. avskrivningar, avskrivningskostnad) enligt kontoplanen
TILLGANG_KATEGORIER = {
    # BAS: 1210 Maskiner och andra tekniska anläggningar, 1220 Inventarier och verktyg,
    # avskrivningar 7831/7832/7835/7834 (maskiner och inventarier) och 7821 (byggnader).
    "inventarier": {"namn": "Inventarier och verktyg", "konton": (1220, 1229, 7832), "ar": 5},
    "maskiner": {"namn": "Maskiner och andra tekniska anläggningar", "konton": (1210, 1219, 7831), "ar": 5},
    "datorer": {"namn": "Datorer", "konton": (1250, 1259, 7835), "ar": 3},
    "bilar": {"namn": "Bilar och andra transportmedel", "konton": (1240, 1249, 7834), "ar": 5},
    "byggnader": {"namn": "Byggnader", "konton": (1110, 1119, 7821), "ar": 50},
}


def skapa_tillgang(db: Session, org_id: int, namn: str, kategori: str, anskaffad: dt.date,
                   varde_ore: int, livslangd_ar: int, bokfor_inkop: bool = False,
                   betalkonto: int = 1930, moms_sats: int = 0) -> models.Anlaggningstillgang:
    """Registrera en anläggningstillgång (och valfritt bokför inköpet).

    Avskrivning: linjär, första året från anskaffningsmånaden."""
    if kategori not in TILLGANG_KATEGORIER:
        raise ValidationError("Välj kategori")
    if not namn.strip():
        raise ValidationError("Namn saknas")
    if varde_ore <= 0:
        raise ValidationError("Anskaffningsvärdet måste vara större än noll")
    if not 1 <= livslangd_ar <= 100:
        raise ValidationError("Ange livslängd i hela år (1–100)")
    if moms_sats not in (0, 25, 12, 6):
        raise ValidationError("Ogiltig momssats")
    tk, ack, kost = TILLGANG_KATEGORIER[kategori]["konton"]
    if bokfor_inkop:
        moms = varde_ore * moms_sats // 100
        rader = [{"konto_nummer": str(tk), "debet": _kr(varde_ore), "kredit": ""}]
        if moms:
            rader.append({"konto_nummer": str(INGAENDE_MOMS_KONTO), "debet": _kr(moms), "kredit": "", "moms_sats": moms_sats})
        rader.append({"konto_nummer": str(betalkonto), "debet": "", "kredit": _kr(varde_ore + moms)})
        create_verifikation(db, org_id, anskaffad, f"Inköp anläggningstillgång: {namn.strip()}", rader)
    tg = models.Anlaggningstillgang(organization_id=org_id, namn=namn.strip()[:200], konto_nummer=tk,
                                    ack_konto_nummer=ack, avskrivningskonto_nummer=kost, anskaffad=anskaffad,
                                    anskaffningsvarde_ore=varde_ore, livstid_manader=livslangd_ar * 12,
                                    proportionell=1)
    db.add(tg)
    db.commit()
    return tg


def avskrivningsplan(tg: models.Anlaggningstillgang) -> list[dict]:
    """Hela planen år för år (oberoende av vad som bokförts): belopp, ack., restvärde."""
    plan, ack, ar = [], 0, tg.anskaffad.year
    kopia = models.Anlaggningstillgang(anskaffad=tg.anskaffad, anskaffningsvarde_ore=tg.anskaffningsvarde_ore,
                                       livstid_manader=tg.livstid_manader, proportionell=tg.proportionell,
                                       avskrivet_ore=0, avskrivet_tom_ar=None)
    while ack < tg.anskaffningsvarde_ore and len(plan) < 120:
        belopp = avskrivning_for_ar(kopia, ar)
        ack += belopp
        kopia.avskrivet_ore = ack
        plan.append({"ar": ar, "belopp": belopp, "ack": ack, "restvarde": tg.anskaffningsvarde_ore - ack})
        ar += 1
    return plan


def tillgangar(db: Session, org_id: int) -> list[models.Anlaggningstillgang]:
    return list(db.scalars(select(models.Anlaggningstillgang).where(
        models.Anlaggningstillgang.organization_id == org_id).order_by(models.Anlaggningstillgang.anskaffad)))


def avskrivningar_att_bokfora(db: Session, org_id: int, ar: int) -> dict:
    """Förhandsvisning för året: vad som bokförs, och vad som blockerar."""
    rader, saknas, senare = [], [], []
    for tg in tillgangar(db, org_id):
        if tg.anskaffad.year > ar:
            continue
        tom = tg.avskrivet_tom_ar
        if tom is not None and tom > ar:
            senare.append(tg)          # senare år redan bokfört
            continue
        if tom == ar:
            continue                   # redan bokfört i år
        forvantat_tom = ar - 1 if tg.anskaffad.year < ar else None
        if forvantat_tom is not None and tom != forvantat_tom and tg.avskrivet_ore < tg.anskaffningsvarde_ore:
            saknas.append(tg)          # ett tidigare år saknar avskrivning
            continue
        belopp = avskrivning_for_ar(tg, ar)
        if belopp:
            rader.append((tg, belopp))
    return {"rader": rader, "summa": sum(b for _, b in rader), "saknas": saknas, "senare": senare}


def bokfor_arets_avskrivningar(db: Session, org_id: int, ar: int) -> models.Verifikation:
    """Bokför årets avskrivningar per 31/12 (en verifikation, en radpar per tillgång).

    Kräver att tidigare år är bokförda i ordning, så att planen aldrig hoppar."""
    f = avskrivningar_att_bokfora(db, org_id, ar)
    if f["saknas"]:
        namn = ", ".join(t.namn for t in f["saknas"])
        raise ValidationError(f"Bokför avskrivningarna för tidigare år först ({namn})")
    if not f["rader"]:
        raise ValidationError(f"Inga avskrivningar att bokföra för {ar}")
    rader = []
    for tg, belopp in f["rader"]:
        rader.append({"konto_nummer": str(tg.avskrivningskonto_nummer), "debet": _kr(belopp), "kredit": ""})
        rader.append({"konto_nummer": str(tg.ack_konto_nummer), "debet": "", "kredit": _kr(belopp)})
    ver = create_verifikation(db, org_id, dt.date(ar, 12, 31), f"Avskrivningar {ar}", rader)
    for tg, belopp in f["rader"]:
        tg.avskrivet_ore += belopp
        tg.avskrivet_tom_ar = ar
    db.commit()
    return ver


def _se_decimal(belopp) -> str:
    """Tillåt int (kronor) eller Decimal-sträng till 2-decimalers sträng."""
    s = str(belopp).strip().replace(" ", "").replace(",", ".")
    d = Decimal(s)
    if d == d.to_integral_value() and "." not in s and "," not in s:
        return str(int(d))
    return f"{d:.2f}"


# ---------- nyckeltal (kap 10, s. 307-313) ----------
def nyckeltal(db: Session, org_id: int, ar: int | None = None) -> dict:
    """Nyckeltal enligt kap 10 (DNA s. 307-316). Alla kvoter None när nämnare saknas.

    - kassalikviditet (s. 312): (omsättningstillgångar - varulager) / kortfristiga skulder
    - balanslikviditet (s. 312): omsättningstillgångar / kortfristiga skulder
    - soliditet (s. 309): eget kapital / totalt kapital (tillgångssidan)
    - räntabilitet_eget_kapital (s. 303): resultat efter finansiella poster / eget kapital
      (före skatt; boken visar både, vi redovisar före skatt och noterar det)
    - rorelsekapital: omsättningstillgångar - kortfristiga skulder
    Klassning i vår kontoplan: tillgångar 1xxx; varulager 1410-1499; likvida medel 19xx;
    eget kapital = BAS kontogrupp 20 (2000-2099), obeskattade reserver 21xx,
    avsättningar 22xx, övriga 2xxx = skulder.
    """
    # balanskonton kumulativt t.o.m. året (ingående balanser följer med)
    saldon = konto_saldon(db, org_id, till_ar=ar) if ar is not None else konto_saldon(db, org_id)
    res = resultatrapport(db, org_id, ar)
    resultat_efter_fin = res["resultat"]  # intäkter (3xxx+8xxx) - kostnader (4xxx-7xxx)
    # tidigare års resultat som ännu inte bokförts mot eget kapital (år utan bokslut)
    tidigare_ej_bokfort = (-sum(s for kn, s in konto_saldon(db, org_id, till_ar=ar - 1).items() if kn >= 3000)
                           if ar is not None else 0)
    tillg = {kn: s for kn, s in saldon.items() if kn < 2000}
    skulder_eget = {kn: s for kn, s in saldon.items() if 2000 <= kn < 3000}
    # BAS kontogrupp 20 = eget kapital (AB: 2081 aktiekapital, 2091 balanserad vinst,
    # 2098 föregående års resultat, 2099 årets resultat).
    eget_konto = set(range(2000, 2100))
    # kapitalkonton har kreditsaldo → negativa saldon i konto_saldon
    # årets bokslutsdisposition (8999 -> 20xx) räknas bort så att årets resultat inte dubbelräknas
    eget_kapital_kapitalkonton = (sum(-s for kn, s in skulder_eget.items() if kn in eget_konto)
                                  - res["disponerat"] + tidigare_ej_bokfort)
    # justerat eget kapital (soliditet, s. 309): kapitalkonton + årets resultat
    eget_kapital = eget_kapital_kapitalkonton + resultat_efter_fin
    # obeskattade reserver (2100-2199) varken eget kapital eller kortfristig skuld
    obeskattade = sum(-s for kn, s in skulder_eget.items() if 2100 <= kn <= 2199)
    ovriga_skulder = sum(-s for kn, s in skulder_eget.items()
                         if kn not in eget_konto and not 2100 <= kn <= 2199)
    totala_tillgangar = sum(tillg.values())
    varulager = sum(s for kn, s in tillg.items() if 1410 <= kn <= 1499)
    likvida = sum(s for kn, s in tillg.items() if 1900 <= kn <= 1999)
    kortfristiga_fordringar = sum(
        s for kn, s in tillg.items() if not (1410 <= kn <= 1499 or 1900 <= kn <= 1999))
    omsattningstillgangar = varulager + likvida + kortfristiga_fordringar
    # BAS grupp 22 = avsättningar, grupp 23 = långfristiga skulder (t.ex. 2350
    # Andra långfristiga skulder till kreditinstitut). Ingen av dem ingår i
    # kortfristiga skulder enligt likviditetsformlerna (s. 312); kortfristiga
    # skulder är grupp 24-29.
    langfristiga_skulder = sum(-s for kn, s in skulder_eget.items()
                               if kn not in eget_konto and 2200 <= kn <= 2399)
    kortfristiga_skulder = ovriga_skulder - langfristiga_skulder

    def kvot(t, n):
        return round(t / n, 3) if n else None

    return {
        "ar": ar,
        "kassalikviditet": kvot(omsattningstillgangar - varulager, kortfristiga_skulder),
        "balanslikviditet": kvot(omsattningstillgangar, kortfristiga_skulder),
        "soliditet": kvot(eget_kapital, totala_tillgangar),
        # räntabilitet (s. 303): räknas på kapitalkonton (årets början), ej på
        # kapital + årets resultat (vore självbelöpande — se bokens resonemang s. 303)
        "rantabilitet_eget_kapital": kvot(resultat_efter_fin, eget_kapital_kapitalkonton),
        "rorelsekapital": omsattningstillgangar - kortfristiga_skulder,
        "detaljer": {
            "eget_kapital": eget_kapital, "totala_tillgangar": totala_tillgangar,
            "varulager": varulager, "likvida_medel": likvida,
            "kortfristiga_fordringar": kortfristiga_fordringar,
            "kortfristiga_skulder": kortfristiga_skulder,
            "langfristiga_skulder": langfristiga_skulder,
            "obeskattade_reserver": obeskattade,
            "resultat": resultat_efter_fin,
        },
    }


# ---------- varutransaktioner (kap 5: reskontra, kreditnotor, lager) ----------
KUND_FORDRINGAR = 1510
LEVERANTOR_SKULDER = 2440
VARULAGER = 1410
VARUINKOP = 4000  # BAS "Inköp av varor från Sverige" (4010 finns inte i BAS)


def _kr(ore: int) -> str:
    """Öre → kronsträng för create_verifikation."""
    return f"{ore / 100:.2f}"


def _moms(netto_ore: int, sats: int) -> int:
    return netto_ore * sats // 100


def varuinkop(db: Session, org_id: int, datum: dt.date, netto_ore: int,
              moms_sats: int = 25, konto: int = VARUINKOP, kreditnota: bool = False,
              text: str | None = None) -> models.Verifikation:
    """Faktura från leverantör: debet kostnadskonto netto + 2641 moms, kredit 2440 total.
    Kreditnota (retur): spegelvänt. moms_sats=0 för ex-moms-bokföring utan momsrad.
    """
    moms = _moms(netto_ore, moms_sats)
    total = netto_ore + moms
    if not kreditnota:
        rader = [{"konto_nummer": str(konto), "debet": _kr(netto_ore), "kredit": ""},
                 {"konto_nummer": str(LEVERANTOR_SKULDER), "debet": "", "kredit": _kr(total)}]
        if moms:
            rader.insert(1, {"konto_nummer": str(INGAENDE_MOMS_KONTO), "debet": _kr(moms), "kredit": "", "moms_sats": moms_sats})
        return create_verifikation(db, org_id, datum, text or "Varuinköp", rader)
    rader = [{"konto_nummer": str(LEVERANTOR_SKULDER), "debet": _kr(total), "kredit": ""},
             {"konto_nummer": str(konto), "debet": "", "kredit": _kr(netto_ore)}]
    if moms:
        rader.append({"konto_nummer": str(INGAENDE_MOMS_KONTO), "debet": "", "kredit": _kr(moms), "moms_sats": moms_sats})
    return create_verifikation(db, org_id, datum, text or "Kreditnota leverantör", rader)


def varuforsaljning(db: Session, org_id: int, datum: dt.date, netto_ore: int,
                    moms_sats: int = 25, konto: int = 3001, kreditnota: bool = False,
                    text: str | None = None) -> models.Verifikation:
    """Faktura till kund: debet 1510 total, kredit försäljningskonto netto + 2611/2621/2631 moms.
    Kreditnota (gottgörelse): spegelvänt.
    """
    moms = _moms(netto_ore, moms_sats)
    total = netto_ore + moms
    if not kreditnota:
        rader = [{"konto_nummer": str(KUND_FORDRINGAR), "debet": _kr(total), "kredit": ""},
                 {"konto_nummer": str(konto), "debet": "", "kredit": _kr(netto_ore)}]
        if moms:
            rader.append({"konto_nummer": str(UTGAENDE_MOMS_KONTO.get(moms_sats, 2611)), "debet": "", "kredit": _kr(moms), "moms_sats": moms_sats})
        return create_verifikation(db, org_id, datum, text or "Varuförsäljning", rader)
    rader = [{"konto_nummer": str(konto), "debet": _kr(netto_ore), "kredit": ""},
             {"konto_nummer": str(KUND_FORDRINGAR), "debet": "", "kredit": _kr(total)}]
    if moms:
        rader.insert(1, {"konto_nummer": str(UTGAENDE_MOMS_KONTO.get(moms_sats, 2611)), "debet": _kr(moms), "kredit": "", "moms_sats": moms_sats})
    return create_verifikation(db, org_id, datum, text or "Kreditnota kund", rader)


def frakt_tull_inkop(db: Session, org_id: int, datum: dt.date, belopp_ore: int,
                     konto: int = VARUINKOP, text: str = "Frakt och tull, köpta varor") -> models.Verifikation:
    """Hemtagningsutgifter belastar varuinköpen (boken s. 120, övning 5.1: 75 tkr via 1910)."""
    return create_verifikation(db, org_id, datum, text, [
        {"konto_nummer": str(konto), "debet": _kr(belopp_ore), "kredit": ""},
        {"konto_nummer": "1930", "debet": "", "kredit": _kr(belopp_ore)},
    ])


def betalning_kund(db: Session, org_id: int, datum: dt.date, belopp_ore: int,
                   text: str = "Betalning från kund") -> models.Verifikation:
    return create_verifikation(db, org_id, datum, text, [
        {"konto_nummer": "1930", "debet": _kr(belopp_ore), "kredit": ""},
        {"konto_nummer": str(KUND_FORDRINGAR), "debet": "", "kredit": _kr(belopp_ore)},
    ])


def betalning_leverantor(db: Session, org_id: int, datum: dt.date, belopp_ore: int,
                         text: str = "Betalning till leverantör") -> models.Verifikation:
    return create_verifikation(db, org_id, datum, text, [
        {"konto_nummer": str(LEVERANTOR_SKULDER), "debet": _kr(belopp_ore), "kredit": ""},
        {"konto_nummer": "1930", "debet": "", "kredit": _kr(belopp_ore)},
    ])


def betalning_leverantor_valuta(db: Session, org_id: int, datum: dt.date,
                                faktura_ore: int, betalning_ore: int,
                                text: str = "Betalning utländsk leverantör") -> models.Verifikation:
    """Betalning av utländsk leverantörsfaktura med kursdifferens
    (boken s. 83-89, övningar 5.11/5.14/5.15: skulden är bokförd till
    fakturakursen, betalning sker till betalningsdagens kurs).
    Differens till 3960 Valutakursvinster (betalat mindre) eller
    7960 Valutakursförluster (betalat mer)."""
    diff = betalning_ore - faktura_ore
    rader = [{"konto_nummer": str(LEVERANTOR_SKULDER), "debet": _kr(faktura_ore), "kredit": ""}]
    if diff >= 0:
        rader.append({"konto_nummer": "7960", "debet": _kr(diff), "kredit": ""})
    rader.append({"konto_nummer": "1930", "debet": "", "kredit": _kr(betalning_ore)})
    if diff < 0:
        rader.append({"konto_nummer": "3960", "debet": "", "kredit": _kr(-diff)})
    return create_verifikation(db, org_id, datum, text, rader)



# ---------- kap 6: fastigheter, aktieplaceringar, AB-skatt ----------
def fastighetskop(db: Session, org_id: int, datum: dt.date, kopsumma_ore: int,
                  tax_byggnad_ore: int, tax_mark_ore: int,
                  text: str = "Inköp fastighet") -> models.Verifikation:
    """Fastighetsinköp (boken s. 113-120, övningar 6.8/6.20): köpesumman
    fördelas på byggnad (1110) och mark (1130) proportionellt mot
    taxeringsvärdet. Betalning via 1930; kreditsidan är alltså 1930.
    """
    total_tax = tax_byggnad_ore + tax_mark_ore
    if total_tax <= 0:
        # buggfix 2026-09-16: taxeringsvärde 0 gav obematt ZeroDivisionError
        raise ValidationError("Taxeringsvärde saknas: fördelning mellan byggnad och mark omöjlig")
    byggnadsandel = round(kopsumma_ore * tax_byggnad_ore / total_tax)
    mark_del = kopsumma_ore - byggnadsandel
    rader = [{"konto_nummer": "1110", "debet": _kr(byggnadsandel), "kredit": ""},
             {"konto_nummer": "1130", "debet": _kr(mark_del), "kredit": ""},
             {"konto_nummer": "1930", "debet": "", "kredit": _kr(kopsumma_ore)}]
    return create_verifikation(db, org_id, datum, text, rader)


def aktieinkop(db: Session, org_id: int, datum: dt.date, belopp_ore: int,
               text: str = "Inköp aktier") -> models.Verifikation:
    """Kortfristig aktieplacering (boken s. 117, övning 6.11): köpnotans
    slutsumma (inkl. courtage/stämpel) till 1810, betalad via 1930."""
    return create_verifikation(db, org_id, datum, text, [
        {"konto_nummer": "1810", "debet": _kr(belopp_ore), "kredit": ""},
        {"konto_nummer": "1930", "debet": "", "kredit": _kr(belopp_ore)},
    ])


def aktieutdelning(db: Session, org_id: int, datum: dt.date, belopp_ore: int,
                   text: str = "Utdelning aktier") -> models.Verifikation:
    """Utdelning på kortfristig placering (s. 117): debet 1930, kredit 8340."""
    return create_verifikation(db, org_id, datum, text, [
        {"konto_nummer": "1930", "debet": _kr(belopp_ore), "kredit": ""},
        {"konto_nummer": "8340", "debet": "", "kredit": _kr(belopp_ore)},
    ])


def aktieforsaljning(db: Session, org_id: int, datum: dt.date, slutsumma_ore: int,
                     bokfort_varde_ore: int, text: str = "Försäljning aktier") -> models.Verifikation:
    """Avyttring av kortfristig placering (s. 117-118): debet 1930 slutsumman,
    kredit 1810 bokfört värde; differens till 8350 (vinst kredit, förlust debet)."""
    diff = slutsumma_ore - bokfort_varde_ore
    rader = [{"konto_nummer": "1930", "debet": _kr(slutsumma_ore), "kredit": ""}]
    if diff >= 0:
        rader.append({"konto_nummer": "8350", "debet": "", "kredit": _kr(diff)})
    else:
        rader.append({"konto_nummer": "8350", "debet": _kr(-diff), "kredit": ""})
    rader.append({"konto_nummer": "1810", "debet": "", "kredit": _kr(bokfort_varde_ore)})
    return create_verifikation(db, org_id, datum, text, rader)


def skatt_paa_arsresultat(db: Session, org_id: int, datum: dt.date, belopp_ore: int,
                          text: str = "Beräknad skatt på årets resultat") -> models.Verifikation:
    """AB:s skattekostnad (boken s. 121-124, övning 6.16): debet 8910,
    kredit 2510 Skatteskulder."""
    return create_verifikation(db, org_id, datum, text, [
        {"konto_nummer": "8910", "debet": _kr(belopp_ore), "kredit": ""},
        {"konto_nummer": "2510", "debet": "", "kredit": _kr(belopp_ore)},
    ])


def valutauppjustering(db: Session, org_id: int, datum: dt.date, konto_nummer: int,
                       bokfort_ore: int, nytt_ore: int, skuld: bool = False,
                       text: str = "Kursjustering utländsk valuta") -> models.Verifikation:
    """Bokslutskursjustering av fordran/skuld i utländsk valuta
    (boken s. 145-146, övning 7.12): differensen till 3960 Valutakursvinster
    (högre fordran / lägre skuld) eller 7960 Valutakursförluster.
    skuld=True: kontot är en skuld (kreditsaldo), riktningarna speglas."""
    diff = nytt_ore - bokfort_ore
    if diff == 0:
        raise ValidationError("Ingen kursdifferens att justera")
    vinst = (diff > 0) if not skuld else (diff < 0)
    till_debet = (diff > 0) if not skuld else (diff < 0)
    rader = [{"konto_nummer": str(konto_nummer),
              "debet": _kr(abs(diff)) if till_debet else "",
              "kredit": "" if till_debet else _kr(abs(diff))}]
    if vinst:
        rader.append({"konto_nummer": "3960", "debet": "", "kredit": _kr(abs(diff))})
    else:
        rader.append({"konto_nummer": "7960", "debet": _kr(abs(diff)), "kredit": ""})
    return create_verifikation(db, org_id, datum, text, rader)


def hb_resultatdisposition(db: Session, org_id: int, ar: int,
                           poster: list[dict], text: str = "Resultatfördelning HB") -> models.Verifikation:
    """Handelsbolagets resultatfördelning (boken s. 163-165, övningar 8.9/8.10):
    debet 8999 Årets vinst, kredit varje delägares resultatandel (2019/2029)."""
    rader = []
    total = 0
    for post in poster:
        belopp = post["belopp_ore"]
        rader.append({"konto_nummer": str(post["kapital_konto"]), "debet": "", "kredit": _kr(belopp)})
        total += belopp
    rader.insert(0, {"konto_nummer": "8999", "debet": _kr(total), "kredit": ""})
    return create_verifikation(db, org_id, dt.date(ar, 12, 31), text, rader)


def lager_avstamning(db: Session, org_id: int, ar: int, inventerat_ore: int,
                     ib_ore: int | None = None) -> list[models.Verifikation]:
    """Bokslutsperiodisering av varulager (bokens metod, övning 5.1):
    uttag ingående lager (debet 4000 / kredit 1410) + inpriser inventerat
    (debet 1410 / kredit 4000). ib läses från 1410:s saldo om inte anges.
    """
    ib = ib_ore if ib_ore is not None else max(0, konto_saldon(db, org_id, ar).get(VARULAGER, 0))
    datum = dt.date(ar, 12, 31)
    ut = []
    if ib:
        ut.append(create_verifikation(db, org_id, datum, f"Uttag lager IB {ar}", [
            {"konto_nummer": str(VARUINKOP), "debet": _kr(ib), "kredit": ""},
            {"konto_nummer": str(VARULAGER), "debet": "", "kredit": _kr(ib)},
        ]))
    if inventerat_ore:
        ut.append(create_verifikation(db, org_id, datum, f"Inpriser lager UB {ar}", [
            {"konto_nummer": str(VARULAGER), "debet": _kr(inventerat_ore), "kredit": ""},
            {"konto_nummer": str(VARUINKOP), "debet": "", "kredit": _kr(inventerat_ore)},
        ]))
    return ut


def bruttoresultat(db: Session, org_id: int, ar: int | None = None) -> dict:
    """Bruttovinst enligt övning 5.1b: nettoförsäljning (3xxx) - kostnad sålda varor (4000);
    pålägg = bruttovinst / kostnad sålda varor; marginal = bruttovinst / nettoförsäljning."""
    saldon = konto_saldon(db, org_id, ar)
    kostnad_sojda_varor = saldon.get(VARUINKOP, 0)
    nattforsaljning = sum(-s for kn, s in saldon.items() if 3000 <= kn <= 3999)
    bruttovinst = nattforsaljning - kostnad_sojda_varor
    return {
        "ar": ar,
        "nettoforsaljning": nattforsaljning,
        "kostnad_sojda_varor": kostnad_sojda_varor,
        "bruttovinst": bruttovinst,
        "palagg": round(bruttovinst / kostnad_sojda_varor, 3) if kostnad_sojda_varor else None,
        "marginal": round(bruttovinst / nattforsaljning, 3) if nattforsaljning else None,
    }


# ---------- värdering enligt kap 7 (lägsta värdets princip, kundförluster) ----------
def lagervarde_styck(inpris_ore: int, nettoomsattningsvarde_ore: int) -> int:
    """Lägsta värdets princip (s. 139-140): lagervärde per enhet = lägst av
    inpris (för varor; tillverkningskostnad för egentillverkade) och
    nettoomsättningsvärde (försäljningspris - försäljningskostnader)."""
    return min(inpris_ore, nettoomsattningsvarde_ore)


def nedskrivning_varulager(db: Session, org_id: int, ar: int, belopp_ore: int,
                           konto: int = VARUINKOP, text: str = "Inkurans varulager") -> models.Verifikation:
    """Lagervärde nedskrivet till lägsta värdet: debet kostnad sålda varor, kredit 1410."""
    datum = dt.date(ar, 12, 31)
    return create_verifikation(db, org_id, datum, text, [
        {"konto_nummer": str(konto), "debet": _kr(belopp_ore), "kredit": ""},
        {"konto_nummer": str(VARULAGER), "debet": "", "kredit": _kr(belopp_ore)},
    ])


def befarad_kundforlust(db: Session, org_id: int, datum: dt.date, belopp_ore: int,
                        text: str = "Befarad förlust på kundfordringar") -> models.Verifikation:
    """Osäker fordran värderas ner vid bokslut (s. 141-142): debet 6352, kredit 1519.
    Fordran står kvar på 1510; 1519 är avräkningspost på tillgångssidan."""
    return create_verifikation(db, org_id, datum, text, [
        {"konto_nummer": "6352", "debet": _kr(belopp_ore), "kredit": ""},
        {"konto_nummer": "1519", "debet": "", "kredit": _kr(belopp_ore)},
    ])


def konstaterad_kundforlust(db: Session, org_id: int, datum: dt.date, nominell_ore: int,
                            utdelning_ore: int = 0, text: str = "Konstaterad kundförlust") -> models.Verifikation:
    """Fordran konstaterat förlorad (konkurs/ackord): debet 1930 ev. utdelning +
    debet 6351 resten, kredit 1510 hela den nominella fordran."""
    forlust = nominell_ore - utdelning_ore
    rader = [{"konto_nummer": str(KUND_FORDRINGAR), "debet": "", "kredit": _kr(nominell_ore)}]
    if utdelning_ore:
        rader.insert(0, {"konto_nummer": "1930", "debet": _kr(utdelning_ore), "kredit": ""})
    rader.insert(0, {"konto_nummer": "6351", "debet": _kr(forlust), "kredit": ""})
    return create_verifikation(db, org_id, datum, text, rader)


# ---------- kund- och leverantörsreskontra ----------
RESKONTRA = {
    "kund": {"namn": "Kundfakturor", "motpart": "Kund", "konto": KUND_FORDRINGAR,
             "intervall": [(3000, 3999)], "resultat_namn": "Intäktskonto", "standard": 3001},
    "leverantor": {"namn": "Leverantörsfakturor", "motpart": "Leverantör", "konto": LEVERANTOR_SKULDER,
                   "intervall": [(1000, 1999), (4000, 7999)], "resultat_namn": "Kostnads-/tillgångskonto",
                   "standard": 4000},
}


def _motpart(db: Session, org_id: int, typ: str, namn: str) -> models.Motpart:
    namn = namn.strip()[:200]
    m = db.scalar(select(models.Motpart).where(models.Motpart.organization_id == org_id,
                                               models.Motpart.typ == typ, models.Motpart.namn == namn))
    if m is None:
        m = models.Motpart(organization_id=org_id, typ=typ, namn=namn)
        db.add(m)
        db.flush()
    return m


def nasta_kundfakturanummer(db: Session, org_id: int) -> str:
    nummer = [int(n) for (n,) in db.execute(select(models.ReskontraFaktura.fakturanummer).where(
        models.ReskontraFaktura.organization_id == org_id, models.ReskontraFaktura.typ == "kund")).all()
        if str(n).isdigit()]
    return str(max(nummer, default=1000) + 1)


def registrera_faktura(db: Session, org_id: int, typ: str, motpart_namn: str, fakturanummer: str,
                       fakturadatum: dt.date, forfallodatum: dt.date, konto: int, netto_ore: int,
                       moms_sats: int = 25, text: str = "") -> models.ReskontraFaktura:
    """Bokför en kund- eller leverantörsfaktura och lägg den i reskontran.

    Kund:       debet 1510 totalt / kredit intäktskonto netto + 26x1 moms
    Leverantör: debet kostnadskonto netto + 2641 moms / kredit 2440 totalt"""
    if typ not in RESKONTRA:
        raise ValidationError("Okänd reskontra")
    r = RESKONTRA[typ]
    if not motpart_namn.strip():
        raise ValidationError(f"{r['motpart']} saknas")
    if not any(lo <= konto <= hi for lo, hi in r["intervall"]):
        grans = " eller ".join(f"{lo}–{hi}" for lo, hi in r["intervall"])
        raise ValidationError(f"{r['resultat_namn']} ska ligga i {grans}")
    if moms_sats not in (25, 12, 6, 0):
        raise ValidationError("Ogiltig momssats")
    if netto_ore <= 0:
        raise ValidationError("Beloppet måste vara större än noll")
    if forfallodatum < fakturadatum:
        raise ValidationError("Förfallodagen kan inte ligga före fakturadatum")
    fakturanummer = (fakturanummer or "").strip()[:50]
    if typ == "kund" and not fakturanummer:
        fakturanummer = nasta_kundfakturanummer(db, org_id)
    if not fakturanummer:
        raise ValidationError("Leverantörens fakturanummer saknas")
    motpart = _motpart(db, org_id, typ, motpart_namn)
    dubblett = db.scalar(select(models.ReskontraFaktura).where(
        models.ReskontraFaktura.organization_id == org_id, models.ReskontraFaktura.typ == typ,
        models.ReskontraFaktura.fakturanummer == fakturanummer,
        *([models.ReskontraFaktura.motpart_id == motpart.id] if typ == "leverantor" else [])))
    if dubblett is not None and dubblett.verifikation.annulled_by_id is None:
        raise ValidationError(f"Faktura {fakturanummer} finns redan"
                              + (f" för {motpart.namn}" if typ == "leverantor" else ""))
    moms = netto_ore * moms_sats // 100
    total = netto_ore + moms
    etikett = f"{'Kundfaktura' if typ == 'kund' else 'Leverantörsfaktura'} {fakturanummer} {motpart.namn}"
    if typ == "kund":
        rader = [{"konto_nummer": str(KUND_FORDRINGAR), "debet": _kr(total)},
                 {"konto_nummer": str(konto), "kredit": _kr(netto_ore), "moms_sats": moms_sats or None}]
        if moms:
            rader.append({"konto_nummer": str(UTGAENDE_MOMS_KONTO[moms_sats]), "kredit": _kr(moms),
                          "moms_sats": moms_sats})
    else:
        rader = [{"konto_nummer": str(konto), "debet": _kr(netto_ore)}]
        if moms:
            rader.append({"konto_nummer": str(INGAENDE_MOMS_KONTO), "debet": _kr(moms), "moms_sats": moms_sats})
        rader.append({"konto_nummer": str(LEVERANTOR_SKULDER), "kredit": _kr(total)})
    ver = create_verifikation(db, org_id, fakturadatum, etikett + (f": {text.strip()}" if text.strip() else ""), rader)
    f = models.ReskontraFaktura(organization_id=org_id, typ=typ, motpart=motpart, fakturanummer=fakturanummer,
                                fakturadatum=fakturadatum, forfallodatum=forfallodatum, text=text.strip(),
                                konto=konto, moms_sats=moms_sats, netto_ore=netto_ore, moms_ore=moms,
                                total_ore=total, verifikation=ver)
    db.add(f)
    db.commit()
    return f


def faktura_betalt(f: models.ReskontraFaktura, per: dt.date | None = None) -> int:
    return sum(b.belopp_ore for b in f.betalningar
               if b.verifikation.annulled_by_id is None and (per is None or b.datum <= per))


def faktura_status(f: models.ReskontraFaktura, idag: dt.date | None = None) -> dict:
    """{'status': annullerad|betald|forfallen|delbetald|obetald, 'kvar': öre, 'dagar_sen': int}"""
    idag = idag or dt.date.today()
    if f.verifikation.annulled_by_id is not None:
        return {"status": "annullerad", "kvar": 0, "dagar_sen": 0}
    kvar = f.total_ore - faktura_betalt(f)
    if kvar <= 0:
        return {"status": "betald", "kvar": 0, "dagar_sen": 0}
    sen = (idag - f.forfallodatum).days
    if sen > 0:
        return {"status": "forfallen", "kvar": kvar, "dagar_sen": sen}
    return {"status": "delbetald" if kvar < f.total_ore else "obetald", "kvar": kvar, "dagar_sen": 0}


def registrera_betalning(db: Session, f: models.ReskontraFaktura, datum: dt.date, belopp_ore: int,
                         konto: int = 1930, bankrad: models.BankRad | None = None) -> models.ReskontraBetalning:
    """Betalning (hel eller del) av en reskontrafaktura."""
    st = faktura_status(f, datum)
    if st["status"] in ("annullerad", "betald"):
        raise ValidationError("Fakturan är redan betald" if st["status"] == "betald" else "Fakturan är annullerad")
    if belopp_ore <= 0:
        raise ValidationError("Beloppet måste vara större än noll")
    if belopp_ore > st["kvar"]:
        raise ValidationError(f"Beloppet är större än det som återstår ({_kr(st['kvar']).replace('.', ',')} kr)")
    if konto not in (1910, 1920, 1930, 1940):
        raise ValidationError("Välj kassa- eller bankkonto")
    if datum < f.fakturadatum:
        raise ValidationError("Betalningen kan inte ligga före fakturadatum")
    b = _kr(belopp_ore)
    if f.typ == "kund":
        rader = [{"konto_nummer": str(konto), "debet": b}, {"konto_nummer": str(KUND_FORDRINGAR), "kredit": b}]
        text = f"Inbetalning kundfaktura {f.fakturanummer} {f.motpart.namn}"
    else:
        rader = [{"konto_nummer": str(LEVERANTOR_SKULDER), "debet": b}, {"konto_nummer": str(konto), "kredit": b}]
        text = f"Betalning leverantörsfaktura {f.fakturanummer} {f.motpart.namn}"
    ver = create_verifikation(db, f.organization_id, datum, text, rader)
    bet = models.ReskontraBetalning(faktura=f, datum=datum, belopp_ore=belopp_ore, verifikation=ver)
    db.add(bet)
    if bankrad is not None:
        bankrad.verifikation_id = ver.id
    db.commit()
    return bet


def reskontra(db: Session, org_id: int, typ: str) -> list[models.ReskontraFaktura]:
    return list(db.scalars(select(models.ReskontraFaktura).where(
        models.ReskontraFaktura.organization_id == org_id, models.ReskontraFaktura.typ == typ)
        .order_by(models.ReskontraFaktura.forfallodatum.desc(), models.ReskontraFaktura.id.desc())))


def reskontra_sammanfattning(db: Session, org_id: int, typ: str, idag: dt.date | None = None) -> dict:
    """Åldersanalys av öppna fakturor + avstämning mot 1510/2440."""
    idag = idag or dt.date.today()
    hinkar = {"ej_forfallet": 0, "1_30": 0, "31_60": 0, "over_60": 0}
    antal_oppna = 0
    for f in reskontra(db, org_id, typ):
        # läget per dagen: fakturor och betalningar till och med idag
        if f.fakturadatum > idag or f.verifikation.annulled_by_id is not None:
            continue
        kvar = f.total_ore - faktura_betalt(f, idag)
        if kvar <= 0:
            continue
        antal_oppna += 1
        d = (idag - f.forfallodatum).days
        st = {"kvar": kvar}
        hinkar["ej_forfallet" if d <= 0 else "1_30" if d <= 30 else "31_60" if d <= 60 else "over_60"] += st["kvar"]
    oppet = sum(hinkar.values())
    konto = RESKONTRA[typ]["konto"]
    saldo = sum(r.debet_ore - r.kredit_ore for v in bokforda(db, org_id) if v.datum <= idag
                for r in v.rader if r.konto_nummer == konto)
    saldo = saldo if typ == "kund" else -saldo  # 1510 debet, 2440 kredit
    return {"hinkar": hinkar, "oppet": oppet, "antal_oppna": antal_oppna, "konto": konto,
            "kontosaldo": saldo, "differens": saldo - oppet}


def bankrad_matchningar(db: Session, org_id: int, rad: models.BankRad) -> list[models.ReskontraFaktura]:
    """Öppna fakturor som en bankrad troligen betalar: rätt riktning och samma belopp
    som återstår, eller fakturanumret i banktexten."""
    typ = "kund" if rad.amount_ore > 0 else "leverantor"
    belopp = abs(rad.amount_ore)
    text = (rad.text or "").lower()
    traffar = []
    for f in reskontra(db, org_id, typ):
        st = faktura_status(f, rad.trans_datum)
        if st["kvar"] <= 0:
            continue
        nummer_i_text = len(f.fakturanummer) >= 3 and f.fakturanummer.lower() in text
        if st["kvar"] == belopp or (nummer_i_text and belopp <= st["kvar"]):
            traffar.append((0 if nummer_i_text and st["kvar"] == belopp else 1 if nummer_i_text else 2, f))
    return [f for _, f in sorted(traffar, key=lambda t: (t[0], t[1].forfallodatum))]


# ---------- bokslutsdispositioner (kap 8: periodiseringsfonder) ----------
def periodiseringsfond_konto(ar: int) -> int:
    """BAS numrerar periodiseringsfonder rullande: 2120 + sista siffran i året
    (2126 = Periodiseringsfond 2026). Avsättningsåret styr kontot."""
    return 2120 + ar % 10


def avsattning_periodiseringsfond(db: Session, org_id: int, ar: int, belopp_ore: int,
                                  fond_konto: int | None = None) -> models.Verifikation:
    """Bokslutsdisposition (s. 153-154): debet 8811, kredit fondkonto.
    Minskar redovisad vinst; beloppet beskattas först vid upplösning."""
    fond_konto = fond_konto if fond_konto is not None else periodiseringsfond_konto(ar)
    return create_verifikation(db, org_id, dt.date(ar, 12, 31), f"Avsättning periodiseringsfond {ar}", [
        {"konto_nummer": "8811", "debet": _kr(belopp_ore), "kredit": ""},
        {"konto_nummer": str(fond_konto), "debet": "", "kredit": _kr(belopp_ore)},
    ])


def upplosning_periodiseringsfond(db: Session, org_id: int, ar: int, belopp_ore: int,
                                  fond_konto: int | None = None) -> models.Verifikation:
    """Upplösning av tidigare fond (s. 153-154b): debet fondkonto, kredit 8810.
    Ökar årets vinst (beskattas nu)."""
    # utan angivet konto: fonden som sattes av för sex år sedan (äldst kvar enligt 6-årsregeln)
    fond_konto = fond_konto if fond_konto is not None else periodiseringsfond_konto(ar - 6)
    return create_verifikation(db, org_id, dt.date(ar, 12, 31), f"Upplösning periodiseringsfond {ar}", [
        {"konto_nummer": str(fond_konto), "debet": _kr(belopp_ore), "kredit": ""},
        {"konto_nummer": "8810", "debet": "", "kredit": _kr(belopp_ore)},
    ])


def obeskattade_reserver(db: Session, org_id: int, ar: int | None = None) -> int:
    """Summan av fondkonton (2100-2199), kreditsaldo i öre."""
    saldon = konto_saldon(db, org_id, ar)
    return sum(-s for kn, s in saldon.items() if 2100 <= kn <= 2199)


# ---------- kap 9: bokslutstablå + årsöverföring ----------
def arsavslut(db: Session, org_id: int, ar: int, kapital_konto: int = 2019,
              datum: dt.date | None = None) -> models.Verifikation:
    """Årsöverföring (kap 2/9): resultatkontona 3000-8999 nollställs, saldot
    överförs till eget kapital. Verifikationen dateras nästa års 1/1 så att
    årets rapporter förblir intakta."""
    saldon = konto_saldon(db, org_id, ar)
    resultat_konton = sorted((kn, s) for kn, s in saldon.items() if 3000 <= kn <= 8999)
    if not resultat_konton:
        raise ValidationError(f"Inga resultatkonton med saldo för {ar}")
    rader = []
    netto = 0
    for kn, saldo in resultat_konton:
        netto += saldo
        # spegelvänd: kreditsaldo (intäkt) -> debet; debetsaldo (kostnad) -> kredit
        rader.append({"konto_nummer": str(kn),
                      "debet": _kr(-saldo) if saldo < 0 else "",
                      "kredit": _kr(saldo) if saldo > 0 else ""})
    rader.append({"konto_nummer": str(kapital_konto),
                  "debet": _kr(netto) if netto > 0 else "",
                  "kredit": _kr(-netto) if netto < 0 else ""})
    d = datum or dt.date(ar + 1, 1, 1)
    return create_verifikation(db, org_id, d, f"Årsöverföring {ar}", rader)


def bokslutstabla(db: Session, org_id: int, ar: int) -> dict:
    """Bokslutstablå (kap 9): resultaträkning + balansräkning + kontrollsummor.
    Balansen justeras med obeskattade reserver och årsresultat."""
    res = resultatrapport(db, org_id, ar)
    bal = balansrapport(db, org_id, ar)
    detalj = nyckeltal(db, org_id, ar)["detaljer"]
    obeskattade = detalj.get("obeskattade_reserver", 0)
    summa_tillgangar = sum(s for _, _, s in bal["tillgangar"])
    eget_kapital = detalj["eget_kapital"] - detalj["resultat"]  # kapitalkonton utan årets resultat
    # balansräkningens kapitalsida: kapitalkonton + årets resultat + obeskattade reserver + skulder
    summa_kapital_skulder = (eget_kapital + detalj["resultat"] + obeskattade
                             + detalj["kortfristiga_skulder"] + detalj["langfristiga_skulder"])
    return {
        "ar": ar,
        "resultatrakning": res,
        "balansrakning": bal,
        "eget_kapital": eget_kapital,
        "obeskattade_reserver": obeskattade,
        "summa_tillgangar": summa_tillgangar,
        "summa_kapital_skulder": summa_kapital_skulder,
        "balanserad": summa_tillgangar == summa_kapital_skulder,
    }


def kassaflodesanalys(db: Session, org_id: int, ar: int) -> dict:
    """Kassaflödesanalys, indirekt metod (kap 11, uppställningsmall övning 11.1).

    Rörelse: rörelseresultat + avskrivningar ± förändring rörelsekapital.
    Investering: förändring anläggningstillgångar (1100-1399, ack-konton exkl).
    Finansiering: förändring eget kapital + avsättningar + finansiella skulder.
    Kontroll: rörelse + investering + finansiering = förändring likvida medel.
    Förenkling: betald skatt = bokförd (MVP), räntor ingår i rörelseresultatet.
    """
    ar_s = konto_saldon(db, org_id, ar)
    ib = konto_saldon(db, org_id, till_ar=ar - 1)
    ub = konto_saldon(db, org_id, till_ar=ar)

    def delta(kn: int) -> int:
        return ub.get(kn, 0) - ib.get(kn, 0)

    res = resultatrapport(db, org_id, ar)
    rorelseresultat = res["resultat"]
    # BAS kontogrupp 78 = avskrivningar enligt plan (7810-7840)
    avskrivningar = sum(s for kn, s in ar_s.items() if 7810 <= kn <= 7849)
    fore_forandring = rorelseresultat + avskrivningar
    forandring_varulager = -delta(1410)
    forandring_kundfordringar = -(delta(1510) + delta(1515))
    forandring_leverantorsskulder = -delta(2440)
    rorelseflode = (fore_forandring + forandring_varulager
                    + forandring_kundfordringar + forandring_leverantorsskulder)

    # ack-konton (1219 Ackumulerade avskrivningar osv.) slutar på 9 — de är inte investeringar
    anlaggning = {kn for kn in set(ub) | set(ib) if 1100 <= kn <= 1399 and kn % 10 != 9}
    investering = -sum(delta(kn) for kn in sorted(anlaggning))

    # BAS: insättningar/uttag och tillskott som påverkar kassan
    eget = {2011, 2013, 2017, 2018, 2081, 2082, 2093, 2094, 2898}
    forandring_eget = -sum(delta(kn) for kn in eget)
    forandring_avsattningar = -sum(delta(kn) for kn in set(ub) | set(ib) if 2100 <= kn <= 2199)
    forandring_finansiella_skulder = -sum(delta(kn) for kn in set(ub) | set(ib) if 2200 <= kn <= 2299)
    finansiering = forandring_eget + forandring_avsattningar + forandring_finansiella_skulder

    total = rorelseflode + investering + finansiering
    likvida_delta = sum(delta(kn) for kn in set(ub) | set(ib) if 1900 <= kn <= 1999)
    return {
        "ar": ar,
        "rorelse": {
            "rorelseresultat": rorelseresultat,
            "avskrivningar": avskrivningar,
            "fore_forandring_rorelsekapital": fore_forandring,
            "varulager": forandring_varulager,
            "kundfordringar": forandring_kundfordringar,
            "leverantorsskulder": forandring_leverantorsskulder,
            "kassaflode": rorelseflode,
        },
        "investering": investering,
        "finansiering": {
            "eget_kapital": forandring_eget,
            "avsattningar": forandring_avsattningar,
            "finansiella_skulder": forandring_finansiella_skulder,
            "kassaflode": finansiering,
        },
        "arets_kassaflode": total,
        "likvida_delta": likvida_delta,
        "kontroll_ok": total == likvida_delta,
    }


# ---------- kap 6: personalkostnader ----------
def loneutbetalning(db: Session, org_id: int, datum: dt.date, brutto_ore: int,
                    skatt_ore: int, kostnads_konto: int = 7010) -> models.Verifikation:
    """Löneutbetalning (s. 103): debet lönekonto bruttolön, kredit 1920 netto,
    kredit 2710 innehållen preliminär skatt."""
    netto = brutto_ore - skatt_ore
    return create_verifikation(db, org_id, datum, "Löneutbetalning", [
        {"konto_nummer": str(kostnads_konto), "debet": _kr(brutto_ore), "kredit": ""},
        {"konto_nummer": "2710", "debet": "", "kredit": _kr(skatt_ore)},
        {"konto_nummer": "1920", "debet": "", "kredit": _kr(netto)},
    ])


def arbetsgivaravgift(db: Session, org_id: int, datum: dt.date, brutto_ore: int,
                      proc: float = 31.42, kostnads_konto: int = 7010) -> models.Verifikation:
    """Arbetsgivaravgifter bokförs som skuld (s. 103): debet lönekonto, kredit 2730.

    proc: full allmän löneavgift = 31,42 % (Skatteverket, gäller 2026; oförändrad
    sedan 2009). Boken använder 35 % (äldre nivå) — skicka proc=35 för orakeltest.
    Enskild firma utan anställda: egenavgifter 28,97 % (2026) hanteras i deklarationen.
    """
    avgift = round(brutto_ore * proc / 100)
    return create_verifikation(db, org_id, datum, "Arbetsgivaravgifter", [
        {"konto_nummer": str(kostnads_konto), "debet": _kr(avgift), "kredit": ""},
        {"konto_nummer": "2730", "debet": "", "kredit": _kr(avgift)},
    ])


def skatteinbetalning(db: Session, org_id: int, datum: dt.date,
                      personalskatt_ore: int, ag_avgift_ore: int) -> models.Verifikation:
    """Betalning till Skatteverket: debet 2710 + debet 2730, kredit 1920."""
    return create_verifikation(db, org_id, datum, "Betalning Skatteverket", [
        {"konto_nummer": "2710", "debet": _kr(personalskatt_ore), "kredit": ""},
        {"konto_nummer": "2730", "debet": _kr(ag_avgift_ore), "kredit": ""},
        {"konto_nummer": "1920", "debet": "", "kredit": _kr(personalskatt_ore + ag_avgift_ore)},
    ])


# ---------- kap 4: spärrning enligt bokföringslagen ----------
def _krav_oppspet_ar(db: Session, org_id: int, datum: dt.date) -> None:
    if db.query(models.SparratAr).filter_by(organization_id=org_id, ar=datum.year).first():
        raise ValidationError(f"År {datum.year} är spärrat (bokföringslagen 4 §): ny/ändrad bokföring kräver myndighetsmedgivande")


def sparra_ar(db: Session, org_id: int, ar: int) -> models.SparratAr:
    """Spärra räkenskapsår efter bokslut. Idempotent."""
    rad = db.query(models.SparratAr).filter_by(organization_id=org_id, ar=ar).first()
    if rad:
        return rad
    rad = models.SparratAr(organization_id=org_id, ar=ar, sparrat_at=dt.date.today())
    db.add(rad)
    from .logg import logga
    logga(db, "ar_last", org_id, text=f"Räkenskapsår {ar}")
    db.commit()
    return rad


def oppna_ar(db: Session, org_id: int, ar: int) -> None:
    """Öppna spärrat år (kräver att händelser bokförs enligt lag — chefens ansvar)."""
    if db.query(models.SparratAr).filter_by(organization_id=org_id, ar=ar).delete():
        from .logg import logga
        logga(db, "ar_oppnat", org_id, text=f"Räkenskapsår {ar}")
    db.commit()


# ---------- bokslut (årsavslut i UI:t) ----------
# AB: 2099 Årets resultat. EF/HB: 2019 Årets resultat, delägare 1.
EGET_KAPITAL_FORSLAG = {"ab": 2099, "ef": 2019, "hb": 2019}


def arets_resultat_ej_bokfort(db: Session, org_id: int, ar: int) -> int:
    """Årets resultat som ännu inte bokförts mot eget kapital (öre, vinst positivt)."""
    return -sum(s for kn, s in konto_saldon(db, org_id, ar).items() if kn >= 3000)


def bokfor_arets_resultat(db: Session, org_id: int, ar: int, kapital_konto: int) -> models.Verifikation:
    """Bokslutsverifikation 31/12: årets resultat förs från 8999 till eget kapital.

    Vinst: debet 8999 / kredit kapitalkonto. Förlust: tvärtom. Bokför bara det
    belopp som ännu inte är bokfört, så den kan köras igen efter sena
    rättelser (då bokförs mellanskillnaden)."""
    if not 2000 <= kapital_konto <= 2099:
        raise ValidationError("Välj ett eget kapital-konto (2000–2099)")
    belopp = arets_resultat_ej_bokfort(db, org_id, ar)
    if belopp == 0:
        raise ValidationError(f"Årets resultat för {ar} är redan bokfört mot eget kapital")
    vinst = belopp > 0
    b = _kr(abs(belopp))
    rader = [
        {"konto_nummer": "8999", "debet": b if vinst else "", "kredit": "" if vinst else b},
        {"konto_nummer": str(kapital_konto), "debet": "" if vinst else b, "kredit": b if vinst else ""},
    ]
    return create_verifikation(db, org_id, dt.date(ar, 12, 31),
                               f"Årets resultat {ar} ({'vinst' if vinst else 'förlust'})", rader)


def bokslut_status(db: Session, org_id: int, ar: int) -> dict:
    """Allt bokslutssidan behöver: resultat, kontroller och spärrstatus."""
    har_ver = db.scalar(select(func.count(models.Verifikation.id)).where(
        models.Verifikation.organization_id == org_id, models.Verifikation.year == ar)) or 0
    obokforda_bank = db.scalar(select(func.count(models.BankRad.id)).where(
        models.BankRad.organization_id == org_id,
        models.BankRad.verifikation_id.is_(None),
        models.BankRad.trans_datum >= dt.date(ar, 1, 1),
        models.BankRad.trans_datum <= dt.date(ar, 12, 31))) or 0
    tidigare_ar = sorted({y for (y,) in db.execute(select(models.Verifikation.year).where(
        models.Verifikation.organization_id == org_id, models.Verifikation.year < ar)).all()})
    tidigare_ej = [(y, b) for y in tidigare_ar if (b := arets_resultat_ej_bokfort(db, org_id, y))]
    ub = konto_saldon(db, org_id, till_ar=ar)
    moms_saldo = -sum(s for kn, s in ub.items() if kn in MOMS_KONTON)
    sparrade = set(sparrade_ar(db, org_id))
    res = resultatrapport(db, org_id, ar)
    per_ar = periodiseringar(db, org_id, ar)
    return {
        "ar": ar,
        "antal_verifikationer": har_ver,
        "resultat": res["resultat"],
        "disponerat": res["disponerat"],
        "ej_bokfort": arets_resultat_ej_bokfort(db, org_id, ar),
        "obokforda_bank": obokforda_bank,
        "tidigare_ej_bokfort": tidigare_ej,
        "tidigare_ej_sparrade": [y for y in tidigare_ar if y not in sparrade],
        "moms_saldo": moms_saldo,
        "sparrat": ar in sparrade,
        "periodiseringar": len([p for p in per_ar if periodisering_status(p) != "annullerad"]),
        # periodiseringar från tidigare år som borde ha återförts under året
        "ej_aterforda_tidigare": len(forfallna_periodiseringar(db, org_id, dt.date(ar, 1, 1))),
        "avskrivningar": avskrivningar_att_bokfora(db, org_id, ar),
        "har_tillgangar": bool(tillgangar(db, org_id)),
        "reskontra": {t: reskontra_sammanfattning(db, org_id, t, dt.date(ar, 12, 31))
                      for t in RESKONTRA if reskontra(db, org_id, t)},
        "moms_ej_redovisad": bool(moms_kvar_att_redovisa(db, org_id, dt.date(ar, 1, 1), dt.date(ar, 12, 31))),
    }


def ar_sparrat(db: Session, org_id: int, ar: int) -> bool:
    """True om räkenskapsåret är låst (bokslut klart)."""
    return db.query(models.SparratAr).filter_by(organization_id=org_id, ar=ar).first() is not None


def sparrade_ar(db: Session, org_id: int) -> list[int]:
    return sorted(a.ar for a in db.query(models.SparratAr).filter_by(organization_id=org_id))
