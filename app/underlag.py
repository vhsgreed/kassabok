"""Verifikationsunderlag (kvitton och fakturor) — lagring och validering.

Bokföringslagen (BFL 5 kap.) kräver att varje bokföringspost har en
verifikation med underlag, och att räkenskapsinformationen bevaras i sju år i
det skick den togs emot. Därför:

* filen sparas **oförändrad** (ingen omkodning, ingen EXIF-strippning) och
  sha256-summan lagras så att man kan visa att den inte ändrats,
* underlag kan inte tas bort när året är låst,
* borttagning loggas inte som radering av verifikationen — verifikationen är
  fortfarande oföränderlig.

Säkerhet (angreppsytan är "användaren laddar upp en fil"):

1. **Filtypen bestäms av innehållet, inte av namnet.** Vi läser magiska bytes
   och accepterar bara PDF, JPEG, PNG och WebP. Filändelsen på disk sätts av
   oss utifrån den sniffade typen. SVG, HTML, skript och allt annat vägras —
   SVG kan innehålla <script> och skulle bli lagrad XSS om den visas inline.
2. **Filnamnet används aldrig i en sökväg.** Namnet på disk är ett slumpat
   uuid4-namn under data/underlag/<org>/. Det uppladdade namnet saneras och
   sparas bara som text för visning.
3. **Storleks- och antalsgränser** innan filen läses in i minnet.
4. **Isolering per organisation** kontrolleras vid både läsning och
   borttagning, och sökvägen valideras mot lagringsroten (skydd mot
   ../-trick om en rad i databasen skulle manipuleras).
5. Svaret sätter nosniff, en CSP som förbjuder allt, och
   Content-Disposition: attachment för PDF.
"""
from __future__ import annotations

import hashlib
import os
import re
import unicodedata
import uuid
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import models
from .services import ValidationError, ar_sparrat

MAX_BYTES = 10 * 1024 * 1024          # 10 MB per fil
MAX_PER_VERIFIKATION = 20
MAX_FILNAMN = 120
# Tak per organisation: utan det kan ett konto fylla serverns disk (20 filer
# à 10 MB per verifikation, och antalet verifikationer är obegränsat).
MAX_TOTALT_BYTES = 2 * 1024 * 1024 * 1024     # 2 GB

# media_typ -> (filändelse, visas inline i webbläsaren)
TILLATNA: dict[str, tuple[str, bool]] = {
    "application/pdf": (".pdf", False),
    "image/jpeg": (".jpg", True),
    "image/png": (".png", True),
    "image/webp": (".webp", True),
}
TILLATNA_TEXT = "PDF, JPEG, PNG eller WebP"


def sniffa(raw: bytes) -> str | None:
    """Media-typ enligt filens första bytes. None = inte en tillåten typ.

    Vi litar aldrig på Content-Type eller filändelsen från klienten."""
    if raw[:5] == b"%PDF-":
        return "application/pdf"
    if raw[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if raw[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    return None


_OTILLATET = re.compile(r"[^0-9A-Za-zÅÄÖåäöÉéÜü \-_.()+&,#]")


def sakert_filnamn(namn: str) -> str:
    """Saneras för visning: ingen sökväg, inga kontrolltecken, rimlig längd.

    Namnet används aldrig för att bygga en sökväg, men det visas i UI:t och i
    Content-Disposition, så det måste vara ofarligt även där."""
    namn = unicodedata.normalize("NFC", namn or "")
    namn = namn.replace("\\", "/").split("/")[-1]           # ta bort kataloger
    namn = "".join(c for c in namn if c.isprintable())       # nollbyte, CR/LF, styrtecken
    namn = _OTILLATET.sub("_", namn).strip(" .")             # ".." och ".htaccess" blir ofarliga
    namn = re.sub(r"_{3,}", "__", namn)
    if not namn:
        namn = "underlag"
    if len(namn) > MAX_FILNAMN:
        stam, _, andelse = namn.rpartition(".")
        andelse = andelse[:10]
        namn = (stam or namn)[: MAX_FILNAMN - len(andelse) - 1] + ("." + andelse if andelse else "")
    return namn


def rot() -> Path:
    """Lagringsrot utanför webbroten. Sätts med BOKFOR_UNDERLAG_DIR."""
    return Path(os.environ.get("BOKFOR_UNDERLAG_DIR", "data/underlag")).resolve()


def sokvag(u: models.Underlag) -> Path:
    """Absolut sökväg till filen, validerad mot lagringsroten."""
    bas = rot()
    p = (bas / u.lagringsnamn).resolve()
    if not p.is_relative_to(bas):       # databasen skulle kunna vara manipulerad
        raise ValidationError("Ogiltig sökväg för underlag")
    return p


def underlag_for(db: Session, org_id: int, verifikation_id: int) -> list[models.Underlag]:
    return list(db.scalars(select(models.Underlag).where(
        models.Underlag.organization_id == org_id,
        models.Underlag.verifikation_id == verifikation_id,
    ).order_by(models.Underlag.id)))


def hamta(db: Session, org_id: int, underlag_id: int) -> models.Underlag:
    """Hämtar ett underlag och kontrollerar att det tillhör organisationen."""
    u = db.get(models.Underlag, underlag_id)
    if u is None or u.organization_id != org_id:
        raise ValidationError("Underlaget finns inte")
    return u


def spara(db: Session, org_id: int, verifikation: models.Verifikation, filnamn: str,
          raw: bytes, user_id: int | None = None) -> models.Underlag:
    """Validerar och lagrar ett underlag för en verifikation."""
    if verifikation.organization_id != org_id:
        raise ValidationError("Verifikationen finns inte")
    if ar_sparrat(db, org_id, verifikation.datum.year):
        raise ValidationError(
            f"{verifikation.datum.year} är låst — lås upp året för att lägga till underlag")
    if not raw:
        raise ValidationError("Filen är tom")
    if len(raw) > MAX_BYTES:
        raise ValidationError(f"Filen är för stor (max {MAX_BYTES // (1024 * 1024)} MB)")
    befintliga = underlag_for(db, org_id, verifikation.id)
    if len(befintliga) >= MAX_PER_VERIFIKATION:
        raise ValidationError(f"Max {MAX_PER_VERIFIKATION} underlag per verifikation")

    anvant = db.scalar(select(func.coalesce(func.sum(models.Underlag.storlek), 0)).where(
        models.Underlag.organization_id == org_id)) or 0
    if anvant + len(raw) > MAX_TOTALT_BYTES:
        raise ValidationError(
            f"Lagringsutrymmet för underlag är slut ({MAX_TOTALT_BYTES // (1024**3)} GB). "
            "Hör av dig så utökar vi det.")

    media_typ = sniffa(raw)
    if media_typ is None:
        raise ValidationError(f"Filtypen stöds inte. Ladda upp {TILLATNA_TEXT}.")
    andelse, _ = TILLATNA[media_typ]

    sha = hashlib.sha256(raw).hexdigest()
    for b in befintliga:
        if b.sha256 == sha:
            raise ValidationError("Samma fil är redan uppladdad på verifikationen")

    # namnet på disk sätts av oss: <org>/<uuid><vår ändelse>
    lagringsnamn = f"{org_id}/{uuid.uuid4().hex}{andelse}"
    mal = (rot() / lagringsnamn).resolve()
    if not mal.is_relative_to(rot()):
        raise ValidationError("Ogiltig sökväg för underlag")
    mal.parent.mkdir(parents=True, exist_ok=True)
    # x = skapa nytt, aldrig skriva över; 0600 så att bara tjänsten läser filen
    fd = os.open(mal, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(raw)
    except Exception:
        mal.unlink(missing_ok=True)
        raise

    u = models.Underlag(
        organization_id=org_id,
        verifikation_id=verifikation.id,
        filnamn=sakert_filnamn(filnamn),
        lagringsnamn=lagringsnamn,
        media_typ=media_typ,
        storlek=len(raw),
        sha256=sha,
        uppladdad_av_id=user_id,
    )
    db.add(u)
    db.flush()
    from .logg import logga
    logga(db, "underlag_uppladdat", org_id, objekt=("verifikation", verifikation.id),
          text=f"{u.filnamn} ({u.storlek} bytes, sha256 {sha[:16]}) på {verifikation.nummer}/{verifikation.year}")
    db.commit()
    return u


def ta_bort(db: Session, org_id: int, underlag_id: int) -> models.Underlag:
    """Tar bort ett underlag. Vägras när året är låst (arkiveringskravet)."""
    u = hamta(db, org_id, underlag_id)
    ver = db.get(models.Verifikation, u.verifikation_id)
    if ver is not None and ar_sparrat(db, org_id, ver.datum.year):
        raise ValidationError(f"{ver.datum.year} är låst — underlaget kan inte tas bort")
    p = sokvag(u)
    from .logg import logga
    logga(db, "underlag_borttaget", org_id, objekt=("verifikation", u.verifikation_id),
          text=f"{u.filnamn} (sha256 {u.sha256[:16]})"
               + (f" från {ver.nummer}/{ver.year}" if ver is not None else ""))
    db.delete(u)
    db.commit()
    p.unlink(missing_ok=True)
    return u


def svarshuvuden(u: models.Underlag) -> dict[str, str]:
    """Rubriker som gör en nedladdning ofarlig även om filen är illasinnad."""
    _, inline = TILLATNA[u.media_typ]
    # filnamnet är sanerat, men vi citerar det ändå och skickar med en
    # ASCII-säker variant först (RFC 6266)
    ascii_namn = (sakert_filnamn(u.filnamn)
                  .encode("ascii", "replace").decode("ascii").replace('"', "_"))
    return {
        "Content-Type": u.media_typ,
        "Content-Disposition": (
            f'{"inline" if inline else "attachment"}; filename="{ascii_namn}"'),
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; sandbox",
        "Cross-Origin-Resource-Policy": "same-origin",
        "Cache-Control": "private, max-age=0, no-store",
    }


def saknar_underlag(db: Session, org_id: int, ar: int | None = None) -> list[models.Verifikation]:
    """Verifikationer utan underlag (bokslutskontroll). Annullerade räknas inte."""
    q = select(models.Verifikation).where(
        models.Verifikation.organization_id == org_id,
        models.Verifikation.annulled_by_id.is_(None),
    )
    if ar is not None:
        q = q.where(models.Verifikation.year == ar)
    med = {u.verifikation_id for u in db.scalars(select(models.Underlag).where(
        models.Underlag.organization_id == org_id))}
    return [v for v in db.scalars(q.order_by(models.Verifikation.datum)) if v.id not in med]
