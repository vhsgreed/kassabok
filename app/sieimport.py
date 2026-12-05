"""SIE4-import: läs in SIE4-fil (t.ex. från Fortnox/Visma/annan bokföring).

Följer docs/feature-export-spec.md: importera det vi själva skriver.
- #VER/#TRANS -> verifikationer via services.create_verifikation (samma
  validering: balans, spärrade år, kontoexistens; löpnummer fortsätter automatiskt
  — SIE-filens nummer bevaras ej vid krock, spec: "remap").
- #KONTO för okända konton skapas automatiskt med namn från filen.
- #IB -> "Ingående balans"-verifikation daterad år-01-01, endast om balanserad
  och inga tidigare år finns bokförda (annars varning, hoppas över).
- #RES läses ej in (deriveras av saldoboken).
"""
from __future__ import annotations

import re
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import models
from .services import ValidationError, create_verifikation

_VER_RE = re.compile(
    r'#VER\s+"?(\w*)"?\s+"?(\d+)"?\s+(\d{8})\s+"(.*)"\s*(\d{8})?(?:\s.*)?$'
)
_VER_FALLBACK_RE = re.compile(
    r'#VER\s+"?(\w*)"?\s+"?(\d+)"?\s+(\d{8})\s+(.+)$'
)
_TRANS_RE = re.compile(
    r'#TRANS\s+"?(\d+)"?\s+(?:\{[^}]*\}\s+)?(-?[\d.,]+)'
)


def _decode(raw: bytes) -> str:
    """Avkodar en SIE-fil.

    SIE 4 anger PC8 (cp437), men de flesta moderna program skriver UTF-8. cp437
    kan avkoda VILKA bytes som helst utan att kasta, så en loop med cp437 först
    gjorde att UTF-8-filer alltid lästes som cp437: "Möbler" blev "M├╢bler",
    permanent, eftersom verifikationer är oföränderliga. Vi provar därför strikt
    UTF-8 först — en ren cp437-fil med svenska tecken är sällan giltig UTF-8, och
    en fil som är giltig i båda är ren ASCII där resultatet ändå blir detsamma."""
    if raw[:3] == b"\xef\xbb\xbf":          # UTF-8 BOM
        return raw[3:].decode("utf-8", errors="replace")
    for enc in ("utf-8", "cp437", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _sie_amount(s: str) -> int:
    """SIE-belopp '1234,56'/'-500'/'123.00' -> öre (både , och . är decimaltecken)."""
    s = s.strip().replace(" ", "").replace(".", ",").rstrip(",")
    if not s or s in "-+":
        return 0
    neg = s.startswith("-")
    s = s.lstrip("+-")
    hel, _, dec = s.partition(",")
    return (-1 if neg else 1) * (int(hel or 0) * 100 + int((dec + "00")[:2]))


def _sie_date(s: str) -> date:
    return date(int(s[:4]), int(s[4:6]), int(s[6:8]))


# Tak mot resursutmattning: en 25 MB SIE-fil kan innehålla drygt en miljon
# #TRANS-rader, vilket byggde lika många ORM-objekt före en enda commit och
# tog slut på minnet efter två minuter. En verklig årsfil för ett mikroföretag
# har storleksordningen tusen rader.
MAX_VERIFIKATIONER = 20_000
MAX_TRANS = 100_000


def parse_sie4(text: str) -> dict:
    """Parsa SIE4-text till en neutral struktur. Kastar ValueError vid trasig fil."""
    orgnr = fnamn = None
    current_rar_year: int | None = None
    rar_years: dict[int, int] = {}  # SIE årsnr (0, -1, ...) -> år
    konton: dict[int, str] = {}
    ver: list[dict] = []
    ib: dict[int, dict[int, int]] = {}  # year -> konto -> öre
    parse_warnings: list[str] = []
    current_ver: dict | None = None
    _antal_trans = [0]

    for raw in text.splitlines():
        line = raw.strip()
        if not line or not line.startswith("#"):
            continue
        if line.startswith("#ORGNR"):
            parts = line.split(None, 1)
            if len(parts) > 1:
                orgnr = parts[1].strip().strip('"').strip()
        elif line.startswith("#FNAMN"):
            parts = line.split(None, 1)
            if len(parts) > 1:
                fnamn = parts[1].strip().strip('"').strip()
        elif line.startswith("#KONTO"):
            m = re.match(r'#KONTO (\d+) "(.*?)"', line)
            if m:
                konton[int(m.group(1))] = m.group(2)
        elif line.startswith("#RAR"):
            parts = line.split()
            if len(parts) >= 3:
                current_rar_year = int(parts[2][:4])
                try:
                    rar_years[int(parts[1])] = current_rar_year
                except ValueError:
                    pass
        elif line.startswith("#VER"):
            m = _VER_RE.match(line)
            if m:
                current_ver = {
                    "nummer": int(m.group(2)),
                    "datum": _sie_date(m.group(3)),
                    "text": m.group(4),
                    "trans": [],
                }
                ver.append(current_ver)
                if len(ver) > MAX_VERIFIKATIONER:
                    raise ValueError(
                        f"Filen innehåller fler än {MAX_VERIFIKATIONER} verifikationer. "
                        "Importera ett räkenskapsår i taget.")
            else:
                # dialektvariation: text utan citattecken, ev. extra fält
                m2 = _VER_FALLBACK_RE.match(line)
                if not m2:
                    raise ValueError(f"Ofullständig VER-rad: {line}")
                text_v = m2.group(4).strip()
                # Släng avslutande extra fält (datumåtergivning, SNI-koder).
                # Gjordes förut med re.sub(r"\s+\d{8}\s*$"), vilket backtrackar
                # kvadratiskt: 80 kB blanksteg tog 60 sekunder och blockerade
                # hela servern. rsplit gör samma sak på linjär tid.
                huvud, _, sista = text_v.rpartition(" ")
                if huvud and len(sista) == 8 and sista.isdigit():
                    text_v = huvud.rstrip()
                if text_v.startswith('"') and text_v.endswith('"'):
                    text_v = text_v[1:-1]
                current_ver = {
                    "nummer": int(m2.group(2)),
                    "datum": _sie_date(m2.group(3)),
                    "text": text_v,
                    "trans": [],
                }
                ver.append(current_ver)
        elif line.startswith("#TRANS"):
            _antal_trans[0] += 1
            if _antal_trans[0] > MAX_TRANS:
                raise ValueError(f"Filen innehåller fler än {MAX_TRANS} konteringsrader.")
            if current_ver is None:
                raise ValueError("TRANS utan VER")
            m = _TRANS_RE.match(line)
            if not m:
                parse_warnings.append(f"TRANS hoppas över (ej numeriskt konto): {line[:60]}")
                continue
            current_ver["trans"].append((int(m.group(1)), _sie_amount(m.group(2))))
        elif line.startswith("#IB"):
            parts = line.split()
            if len(parts) >= 4:
                # SIE 4B: #IB årsnr konto saldo [kvantitet]
                year = rar_years.get(int(parts[1]))
                if year is not None:
                    ib.setdefault(year, {})[int(parts[2])] = _sie_amount(parts[3])
            elif len(parts) == 3 and current_rar_year is not None:
                # äldre egen dialekt: #IB konto saldo (under senaste #RAR)
                ib.setdefault(current_rar_year, {})[int(parts[1])] = _sie_amount(parts[2])

    if not ver and not ib:
        raise ValueError("Ingen bokföring hittades i filen (saknar VER/IB)")

    for v in ver:
        v["year"] = v["datum"].year
        if sum(b for _, b in v["trans"]) != 0:
            raise ValueError(
                f"Verifikation {v['nummer']} ({v['datum']}) balanserar inte"
            )

    return {
        "orgnr": orgnr,
        "fnamn": fnamn,
        "konton": konton,
        "ver": ver,
        "ib": ib,
        "parse_warnings": parse_warnings,
    }


def import_sie4(db: Session, org: models.Organization, text: str) -> dict:
    """Importera SIE4 till organisation. Returnerar sammanfattning.

    Kastar ValidationError vid blockerande fel (spärrat år, obalans).
    Validerar ALLT innan något skapas.
    """
    parsed = parse_sie4(text)
    warnings: list[str] = list(parsed.get("parse_warnings", []))

    # 1. konton: skapa saknade (endast BAS 4-siffriga 1000-9999 — saldoboken är
    #    4-siffrig per design; övriga konton hanteras per verifikation nedan).
    #    Konton som används i TRANS men saknar #KONTO-rad skapas också.
    anvanda = {kn for v in parsed["ver"] for kn, _ in v["trans"]}
    skapade_konton = 0
    for kn in sorted(set(parsed["konton"]) | anvanda):
        if 1000 <= kn <= 9999 and db.get(models.Konto, kn) is None:
            namn = parsed["konton"].get(kn) or f"Konto {kn} (importerad)"
            db.add(models.Konto(nummer=kn, namn=namn, organization_id=org.id,
                                klass=kn // 1000, grupp=kn // 100))
            skapade_konton += 1
    if skapade_konton:
        db.commit()

    # 2. spärrade år: blockerande
    for v in parsed["ver"]:
        if db.query(models.SparratAr).filter_by(
                organization_id=org.id, ar=v["year"]).first():
            raise ValidationError(
                f"År {v['year']} är spärrat — import till spärrat år vägras")

    # 3. ingående balans: endast om balanserad och inget tidigare år är bokfört
    ib_skapat = 0
    bokade_ar = {y for (y,) in db.execute(
        select(models.Verifikation.year).where(
            models.Verifikation.organization_id == org.id)).all()}
    for year, per_konto_all in sorted(parsed["ib"].items()):
        per_konto = {k: b for k, b in per_konto_all.items() if 1000 <= k <= 9999}
        utanfor = set(per_konto_all) - set(per_konto)
        if utanfor:
            warnings.append(
                f"IB {year}: konton utanför BAS 4-siffrigt intervall hoppas över: "
                f"{', '.join(str(k) for k in sorted(utanfor))}")
        if all(b == 0 for b in per_konto.values()):
            continue
        if any(y < year for y in bokade_ar):
            warnings.append(f"IB {year} hoppas över: tidigare år är redan bokförda här")
            continue
        summa = sum(per_konto.values())
        if summa != 0:
            warnings.append(
                f"IB {year} hoppas över: balanserar inte (skillnad "
                f"{summa / 100:,.2f} kr) — kontrollkrav uppfylls ej")
            continue
        rader = []
        for kn, b in sorted(per_konto.items()):
            if b > 0:
                rader.append({"konto_nummer": str(kn), "debet": f"{b // 100},{b % 100:02d}"})
            elif b < 0:
                rader.append({"konto_nummer": str(kn), "kredit": f"{-b // 100},{-b % 100:02d}"})
        create_verifikation(db, org.id, date(year, 1, 1),
                            "Ingående balans (importerad)", rader)
        ib_skapat += 1

    # 4. verifikationer
    importerade = 0
    for v in parsed["ver"]:
        rader = []
        utanfor = set()
        for kn, b in v["trans"]:
            if not (1000 <= kn <= 9999):
                utanfor.add(kn)
                continue
            if b == 0:
                continue
            if b > 0:
                rader.append({"konto_nummer": str(kn), "debet": f"{b // 100},{b % 100:02d}"})
            else:
                rader.append({"konto_nummer": str(kn), "kredit": f"{-b // 100},{-b % 100:02d}"})
        if utanfor:
            warnings.append(
                f"Verifikation {v['nummer']} ({v['datum']}) hoppas över: konton utanför "
                f"BAS 4-siffrigt intervall: {', '.join(str(k) for k in sorted(utanfor))}")
            continue
        if not rader:
            continue
        text_v = v["text"] or "Importerad verifikation"
        if str(v["nummer"]) not in text_v:
            text_v = f"{text_v} (SIE nr {v['nummer']})"
        create_verifikation(db, org.id, v["datum"], text_v, rader)
        importerade += 1

    return {
        "importerade": importerade,
        "ib_skapat": ib_skapat,
        "konton_skapade": skapade_konton,
        "warnings": warnings,
    }
