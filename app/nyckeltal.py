"""Logik för /nyckeltal — gratisprovet: validering, kö, kalkylblad.

Själva utdraget ligger i nyckeltal_extract.py; den här modulen äger
reglerna kring förfrågan (Luhn, taksatser, GDPR-renskning) så att de kan
testas utan nätverk.
"""
from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from . import models, nyckeltal_extract

MAX_ORGNR = 20                 # brevets löfte: upp till 20 organisationsnummer
MAX_PER_EPOST_PER_DYGN = 1
MAX_TOTAL_PER_DYGN = 20
SPARA_DAGAR = 30               # e-post + orgnr raderas därefter (integritetspolicyn)

_EPOST_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]{2,}$")


def luhn_ok(orgnr: str) -> bool:
    """Svenskt organisationsnummer: 10 siffror med Luhn-kontrollsiffra."""
    if len(orgnr) != 10 or not orgnr.isdigit():
        return False
    total = 0
    for i, c in enumerate(reversed(orgnr)):
        d = int(c)
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def normalisera_orgnr(text: str) -> tuple[list[str], list[str]]:
    """Rad-/kommaavgränsad text -> (giltiga, felaktiga) 10-siffriga orgnr."""
    giltiga, felaktiga, sedda = [], [], set()
    for rad in re.split(r"[\s,;]+", text):
        o = re.sub(r"\D", "", rad)
        if not o:
            continue
        if not luhn_ok(o):
            felaktiga.append(rad.strip())
            continue
        if o not in sedda:
            sedda.add(o)
            giltiga.append(o)
    return giltiga, felaktiga


def skapa_forfragan(db: Session, epost: str, orgnrs: list[str]) -> models.NyckeltalRequest:
    """Köa en beställning. Taksatser kastar ValueError med ett meddelande som
    går rakt ut till besökaren — utan att avslöja andras beställningar."""
    epost = epost.strip().lower()
    if not _EPOST_RE.match(epost):
        raise ValueError("Ogiltig e-postadress.")
    if not orgnrs:
        raise ValueError("Fyll i minst ett organisationsnummer.")
    if len(orgnrs) > MAX_ORGNR:
        raise ValueError(f"Högst {MAX_ORGNR} organisationsnummer per prov, "
                         f"du skrev {len(orgnrs)}.")
    dygn = datetime.now(UTC) - timedelta(hours=24)
    if db.scalar(select(func.count(models.NyckeltalRequest.id))
                 .where(models.NyckeltalRequest.email == epost,
                        models.NyckeltalRequest.created > dygn)):
        raise ValueError("Det finns redan en beställning på den här adressen. "
                         "Siffrorna kommer inom ett dygn — behöver du fler "
                         "organisationsnummer, svara på bekräftelsen.")
    if db.scalar(select(func.count(models.NyckeltalRequest.id))
                 .where(models.NyckeltalRequest.created > dygn)) >= MAX_TOTAL_PER_DYGN:
        raise ValueError("Många prov just nu. Försök igen imorgon — eller "
                         "mejla karl@saldoboken.se så löser vi det direkt.")
    begaran = models.NyckeltalRequest(
        email=epost, orgnr_json=",".join(orgnrs), status="pending")
    db.add(begaran)
    db.commit()
    db.refresh(begaran)
    return begaran


def rensa_gamla(db: Session) -> int:
    """GDPR: e-post + orgnr sparas max SPARA_DAGAR dagar."""
    grans = datetime.now(UTC) - timedelta(days=SPARA_DAGAR)
    res = db.execute(delete(models.NyckeltalRequest)
                     .where(models.NyckeltalRequest.created < grans)
                     .execution_options(synchronize_session=False))
    db.commit()
    return res.rowcount or 0


def kor_en_omgang(db: Session, log=print) -> dict:
    """Arbetarens ett varv: en utdragssökning för ALLA väntande beställningar
    (en skanning tjänar alla), sedan ett brev per beställning."""
    rensade = rensa_gamla(db)
    vanta = list(db.scalars(select(models.NyckeltalRequest)
                            .where(models.NyckeltalRequest.status == "pending")))
    if not vanta:
        return {"vanta": 0, "skickade": 0, "fel": 0, "rensade": rensade}

    alla: set[str] = set()
    for b in vanta:
        alla |= set(b.orgnr_json.split(","))
    log(f"nyckeltal: {len(vanta)} beställning(ar), {len(alla)} unika orgnr")
    found, scanned = nyckeltal_extract.samla(set(alla), log=log)

    skickade, fel = 0, 0
    for b in vanta:
        b.status = "running"
        db.commit()
        orgnrs = set(b.orgnr_json.split(","))
        try:
            delvis = {o: found[o] for o in orgnrs if o in found}
            funna = sorted(delvis)
            saknade = sorted(orgnrs - set(funna))
            rows = nyckeltal_extract.rader(delvis)
            meta = {
                "Källa": "Bolagsverket — Värdefulla datamängder "
                         "(inlämnade årsredovisningar, iXBRL)",
                "Genererad": datetime.now(UTC).date().isoformat(),
                "Bolag efterfrågade": len(orgnrs),
                "Bolag funna": len(funna),
                "Ej funna (ingen digital årsredovisning funnen)": ", ".join(saknade) or "inga",
                "Notering": "Upp till tre år per bokslut, räknat från "
                            "jämförelsekolumnerna. Siffror bolaget inte redovisat "
                            "lämnas tomma — aldrig uppskattade.",
            }
            xlsx = nyckeltal_extract.bygg_xlsx(rows, meta)
            text = _brev_text(funna, saknade)
            from . import mail
            from .config import get_settings
            skickat = mail.skicka_med_bilaga(
                b.email, "Dina nyckeltal från Bolagsverket", text,
                "nyckeltal.xlsx", xlsx,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                avsant=get_settings().nyckeltal_from)
            if not skickat:
                raise RuntimeError("brevet avvisades av transporten (se loggen)")
            b.status, b.sent = "done", datetime.now(UTC)
            skickade += 1
        except Exception as e:  # brevet får aldrig fälla loopen
            b.status, b.felmeddelande = "error", str(e)[:500]
            fel += 1
            log(f"  ! beställning {b.id} ({b.email}): {e}")
        db.commit()
    return {"vanta": len(vanta), "skickade": skickade, "fel": fel,
            "rensade": rensade, "batches": len(scanned)}


def _brev_text(funna: list[str], saknade: list[str]) -> str:
    rader_text = [
        "Hej,",
        "",
        "här kommer nyckeltalen ur de inlämnade årsredovisningarna för de",
        "organisationsnummer du skickade. Riktiga siffror ur de bokslut bolagen",
        "faktiskt lämnat in — inga uppskattningar. Se fliken Källa i bilagan.",
        "",
        f"Bolag med träff: {len(funna)}",
    ]
    if saknade:
        rader_text.append(f"Utan digital årsredovisning i vårt urval: {', '.join(saknade)}")
    rader_text += [
        "",
        "Om du vill ha djupare historik, fler bolag eller något annat urkat:",
        "svara på det här brevet så ordnar jag det.",
        "",
        "Vänliga hälsningar",
        "Karl Sundström",
        "saldoboken.se",
    ]
    return "\n".join(rader_text)
