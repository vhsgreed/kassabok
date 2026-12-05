"""Ändringslogg (behandlingshistorik).

Bokföringslagen kräver att det går att följa hur bokföringen har behandlats.
Verifikationerna själva är oföränderliga, men vem som bokförde, annullerade,
låste ett år, bytte lösenord eller bjöd in en revisor syns bara här.

Två egenskaper är viktiga:

1. **Loggen skrivs i samma transaktion som ändringen.** `logga()` lägger bara
   till en rad i sessionen; den som anropar committar. Antingen sparas både
   ändringen och loggraden, eller ingetdera.
2. **Loggen går inte att ändra i efterhand utan att det syns.** Varje rad bär
   sha256(föregående hash + radens innehåll), i en kedja per företag.
   `verifiera_kedja()` räknar om kedjan och pekar ut första brottet.

Vem som gjorde ändringen läses ur `db.info`, som require_login fyller i för
varje anrop. Tjänstelagret behöver därför inte skicka användaren genom varje
funktion.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json

from sqlalchemy import event, select
from sqlalchemy.orm import Session

from . import models

# typ -> svensk etikett i gränssnittet
TYPER = {
    # konto och säkerhet
    "konto_skapat": "Konto skapat",
    "inloggning": "Inloggning",
    "inloggning_misslyckad": "Misslyckad inloggning",
    "inloggning_sparrad": "Inloggning spärrad",
    "utloggning": "Utloggning",
    "sessioner_avslutade": "Andra sessioner utloggade",
    "losenord_andrat": "Lösenord ändrat",
    "losenord_aterstallt": "Lösenord återställt",
    "aterstallning_begard": "Återställning begärd",
    "email_verifierad": "E-post verifierad",
    "tvafaktor_aktiverad": "Tvåfaktor aktiverad",
    "tvafaktor_avaktiverad": "Tvåfaktor avaktiverad",
    "tvafaktor_misslyckad": "Fel tvåfaktorskod",
    "aterstallningskod_anvand": "Återställningskod använd",
    "aterstallningskoder_nya": "Nya återställningskoder",
    # medlemmar
    "medlem_inbjuden": "Medlem inbjuden",
    "inbjudan_aterkallad": "Inbjudan återkallad",
    "medlem_ansluten": "Medlem ansluten",
    "medlem_roll_andrad": "Roll ändrad",
    "medlem_borttagen": "Medlem borttagen",
    "foretag_bytt": "Bytte företag",
    # bokföring
    "verifikation_skapad": "Verifikation bokförd",
    "verifikation_annullerad": "Verifikation annullerad",
    "underlag_uppladdat": "Underlag uppladdat",
    "underlag_borttaget": "Underlag borttaget",
    "ar_last": "År låst",
    "ar_oppnat": "År öppnat",
    "installningar_andrade": "Inställningar ändrade",
    "import_sie": "SIE-import",
    "import_bank": "Bankimport",
    "export": "Export",
    "konto_tillagt": "Konto tillagt",
}

SAKERHET = {"inloggning", "inloggning_misslyckad", "inloggning_sparrad", "utloggning",
            "sessioner_avslutade", "losenord_andrat", "losenord_aterstallt", "aterstallning_begard",
            "email_verifierad", "tvafaktor_aktiverad", "tvafaktor_avaktiverad",
            "tvafaktor_misslyckad", "aterstallningskod_anvand", "aterstallningskoder_nya",
            "konto_skapat"}

_CACHE = "logg_senaste_hash"   # db.info-nyckel: {org_id: senaste hash} i pågående transaktion


@event.listens_for(Session, "after_rollback")
def _glom_cache(session, *_):
    """Efter en rollback stämmer inte den cachade kedjetoppen längre."""
    session.info.pop(_CACHE, None)


@event.listens_for(Session, "after_commit")
def _glom_cache_efter_commit(session):
    # en annan process kan ha skrivit mellan våra transaktioner
    session.info.pop(_CACHE, None)


def _innehall(h: models.Handelse) -> str:
    """Kanonisk text som hashas. Tiden normaliseras till UTC utan tidszonsinfo,
    eftersom SQLite inte bevarar tidszonen och kedjan måste gå att räkna om."""
    tid = h.tid
    if tid.tzinfo is not None:
        tid = tid.astimezone(dt.UTC).replace(tzinfo=None)
    return json.dumps([h.organization_id, h.user_id, tid.isoformat(timespec="microseconds"),
                       h.typ, h.objekt_typ, h.objekt_id, h.text, h.ip],
                      ensure_ascii=False, separators=(",", ":"))


def _rad_hash(foregaende: str | None, h: models.Handelse) -> str:
    return hashlib.sha256(((foregaende or "") + "|" + _innehall(h)).encode("utf-8")).hexdigest()


def _kedjetopp(db: Session, org_id: int | None) -> str | None:
    cache = db.info.setdefault(_CACHE, {})
    if org_id in cache:
        return cache[org_id]
    q = select(models.Handelse.hash).order_by(models.Handelse.id.desc()).limit(1)
    q = q.where(models.Handelse.organization_id.is_(None) if org_id is None
                else models.Handelse.organization_id == org_id)
    topp = db.scalar(q)
    cache[org_id] = topp
    return topp


def logga(db: Session, typ: str, org_id: int | None = None, *, objekt: tuple[str, int] | None = None,
          text: str = "", user_id: int | None = None, ip: str | None = None) -> models.Handelse:
    """Lägg till en loggrad i sessionen. Anroparen committar.

    user_id och ip tas från db.info (satt av require_login) om de inte anges."""
    if typ not in TYPER:
        raise ValueError(f"Okänd händelsetyp: {typ}")
    h = models.Handelse(
        organization_id=org_id,
        user_id=user_id if user_id is not None else db.info.get("user_id"),
        tid=dt.datetime.now(dt.UTC).replace(tzinfo=None),
        typ=typ,
        objekt_typ=objekt[0] if objekt else None,
        objekt_id=objekt[1] if objekt else None,
        text=(text or "")[:1000],
        ip=(ip if ip is not None else db.info.get("ip")),
    )
    h.foregaende_hash = _kedjetopp(db, org_id)
    h.hash = _rad_hash(h.foregaende_hash, h)
    db.add(h)
    db.info.setdefault(_CACHE, {})[org_id] = h.hash
    return h


def handelser(db: Session, org_id: int, *, typ: str | None = None, user_id: int | None = None,
              sakerhet: bool | None = None, fran: dt.date | None = None, till: dt.date | None = None,
              sida: int = 1, per_sida: int = 50) -> tuple[list[models.Handelse], int]:
    """Företagets händelser, nyast först, med filter och sidindelning."""
    from sqlalchemy import func
    villkor = [models.Handelse.organization_id == org_id]
    if typ:
        villkor.append(models.Handelse.typ == typ)
    if user_id:
        villkor.append(models.Handelse.user_id == user_id)
    if sakerhet is True:
        villkor.append(models.Handelse.typ.in_(SAKERHET))
    elif sakerhet is False:
        villkor.append(models.Handelse.typ.not_in(SAKERHET))
    if fran:
        villkor.append(models.Handelse.tid >= dt.datetime.combine(fran, dt.time.min))
    if till:
        villkor.append(models.Handelse.tid < dt.datetime.combine(till + dt.timedelta(days=1), dt.time.min))
    totalt = db.scalar(select(func.count(models.Handelse.id)).where(*villkor)) or 0
    sida = max(1, sida)
    rader = list(db.scalars(select(models.Handelse).where(*villkor)
                            .order_by(models.Handelse.id.desc())
                            .offset((sida - 1) * per_sida).limit(per_sida)))
    return rader, totalt


def verifiera_kedja(db: Session, org_id: int | None) -> dict:
    """Räknar om hashkedjan för ett företag.

    Returnerar {"ok": bool, "antal": n, "fel_vid": id|None, "orsak": text}."""
    q = select(models.Handelse).order_by(models.Handelse.id)
    q = q.where(models.Handelse.organization_id.is_(None) if org_id is None
                else models.Handelse.organization_id == org_id)
    foregaende = None
    antal = 0
    for h in db.scalars(q):
        antal += 1
        if h.foregaende_hash != foregaende:
            return {"ok": False, "antal": antal, "fel_vid": h.id,
                    "orsak": "en rad före denna saknas eller har ändrats"}
        if _rad_hash(foregaende, h) != h.hash:
            return {"ok": False, "antal": antal, "fel_vid": h.id,
                    "orsak": "radens innehåll har ändrats efter att den skrevs"}
        foregaende = h.hash
    return {"ok": True, "antal": antal, "fel_vid": None, "orsak": ""}
