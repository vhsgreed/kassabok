"""Data export: SIE4, CSV, JSON (docs/feature-export-spec.md).

Read-only. Amounts stored as öre; SIE/CSV want comma-decimal SEK strings.
SIE4 targets PC8/CP437 encoding with Swedish charset as decided in spec.

SIE4 structure per spec:
  header (#FLAGGA/#PROGRAM/#FORMAT/#SIETYP/#GEN/#FNAMN/#ORGNR)
  #KONTO for accounts in use
  #RAR -1, -2 ... for exported years (latest first)
  per year ascending: #IB (balance accounts), #VER/#TRANS, #UB, #RES
"""
from __future__ import annotations

import csv
import io
import json
import zipfile
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import models

PROGRAM_NAME = "Saldoboken"
PROGRAM_VERSION = "0.1"


# ---------- shared helpers ----------

def ore_to_comma(ore: int) -> str:
    """123456 -> '1234,56' ; -500 -> '-5,00' (integer math, no floats)."""
    sign = "-" if ore < 0 else ""
    ore = abs(ore)
    return f"{sign}{ore // 100},{ore % 100:02d}"


def ore_to_sie(ore: int) -> str:
    """SIE-belopp: decimalPUNKT enligt SIE 4B (123456 -> '1234.56')."""
    return ore_to_comma(ore).replace(",", ".")


def _sie_text(s: str) -> str:
    """Text i ett SIE-fält.

    Radbrytningar och styrtecken måste bort: SIE är radbaserat, så ett \n i en
    verifikationstext (som kan komma från en importerad fil eller ett API)
    skulle annars kunna skriva in egna #-poster i exportfilen."""
    s = "".join(" " if c in "\r\n\t" else c for c in s if c.isprintable() or c in "\r\n\t")
    return s.replace("\\", "/").replace('"', "'")


# Excel och Google Sheets tolkar en cell som börjar med = + - @ (eller tabb/CR)
# som en formel. Texter i bokföringen kan komma utifrån — från en bankfil eller
# en SIE-import — så de neutraliseras vid CSV-export. Värdet ändras inte, det
# får ett inledande apostrof som kalkylprogrammen tolkar som "detta är text".
_FORMELSTART = ("=", "+", "-", "@", "\t", "\r")


def _csv_sakert(varde):
    if isinstance(varde, str) and varde.startswith(_FORMELSTART):
        return "'" + varde
    return varde


def _csv_rad(w, rad):
    w.writerow([_csv_sakert(v) for v in rad])


def _sie_date(d: date) -> str:
    return d.strftime("%Y%m%d")


def _cp437_safe(s: str) -> str:
    return s.encode("cp437", errors="replace").decode("cp437")


def _balance_klass(nummer: int) -> bool:
    """BAS: 1xxx-2xxx are balance accounts, 3xxx-8xxx result."""
    return 1000 <= nummer <= 2999


# ---------- data collection ----------

def collect(db: Session, org_id: int) -> dict:
    """Read-only snapshot of an organization's FULL history.

    Year filtering happens in the renderers — SIE4 single-year exports still
    need complete prior history to compute correct #IB.
    """
    verifikationer = db.scalars(
        select(models.Verifikation)
        .where(models.Verifikation.organization_id == org_id)
        .order_by(models.Verifikation.year, models.Verifikation.nummer)
    ).all()

    rows_by_ver: dict[int, list[models.VerifikationsRad]] = {}
    used_konto: set[int] = set()
    for v in verifikationer:
        rader = list(db.scalars(
            select(models.VerifikationsRad).where(
                models.VerifikationsRad.verifikation_id == v.id
            )
        ))
        rows_by_ver[v.id] = rader
        used_konto.update(r.konto_nummer for r in rader)

    konton = {k.nummer: k for k in db.scalars(
        select(models.Konto).where(models.Konto.nummer.in_(used_konto))
    )} if used_konto else {}

    assets = list(db.scalars(select(models.Anlaggningstillgang).where(
        models.Anlaggningstillgang.organization_id == org_id
    )))
    sparr = {s.ar: s.sparrat_at for s in db.scalars(select(models.SparratAr).where(
        models.SparratAr.organization_id == org_id
    ))}
    org = db.get(models.Organization, org_id)

    all_years = sorted({v.year for v in verifikationer})
    return {
        "org": org,
        "all_years": all_years,
        "verifikationer": verifikationer,
        "rows_by_ver": rows_by_ver,
        "konton": konton,
        "assets": assets,
        "sparr": sparr,
    }


def _year_verifikationer(data: dict, year: int) -> list:
    return [v for v in data["verifikationer"] if v.year == year]


def _movement_ore(data: dict, year: int, konto_nummer: int) -> int:
    return sum(
        r.debet_ore - r.kredit_ore
        for v in _year_verifikationer(data, year)
        for r in data["rows_by_ver"][v.id]
        if r.konto_nummer == konto_nummer
    )


# ---------- SIE4 ----------

def render_sie4(data: dict, only_year: int | None = None) -> str:
    org = data["org"]
    gen = _sie_date(date.today())
    out: list[str] = []

    out.append("#FLAGGA 0")
    out.append(f'#PROGRAM "{PROGRAM_NAME} {PROGRAM_VERSION}" "{gen}"')
    out.append("#FORMAT PC8")
    out.append("#SIETYP 4")
    out.append(f"#GEN {gen}")
    out.append(f'#FNAMN "{_sie_text(org.name)}"')
    if org.orgnr:
        digits = "".join(c for c in org.orgnr if c.isdigit())
        if digits:
            out.append(f"#ORGNR {digits}")

    for knum in sorted(data["konton"]):
        out.append(f'#KONTO {knum} "{_sie_text(data["konton"][knum].namn)}"')

    years = [only_year] if only_year is not None else data["all_years"]
    # SIE 4B: årsnr 0 = senaste räkenskapsåret, -1 = året före osv.
    arsnr = {y: -i for i, y in enumerate(sorted(years, reverse=True))}
    for y in sorted(years, reverse=True):
        out.append(f"#RAR {arsnr[y]} {y}0101 {y}1231")

    # running balance over the FULL history, emitting only requested years
    balance_ore: dict[int, int] = {}
    ib_lines: list[str] = []
    ub_lines: list[str] = []
    res_lines: list[str] = []
    ver_lines: list[str] = []
    for y in data["all_years"]:
        ib_snapshot = dict(balance_ore)
        for knum in data["konton"]:
            balance_ore[knum] = balance_ore.get(knum, 0) + _movement_ore(data, y, knum)
        if y not in years:
            continue
        n = arsnr[y]
        year_vers = _year_verifikationer(data, y)
        used = {r.konto_nummer for v in year_vers for r in data["rows_by_ver"][v.id]}
        for knum in sorted(data["konton"]):
            if _balance_klass(knum):
                ib_lines.append(f"#IB {n} {knum} {ore_to_sie(ib_snapshot.get(knum, 0))}")
                ub_lines.append(f"#UB {n} {knum} {ore_to_sie(balance_ore.get(knum, 0))}")
            elif knum in used:
                # RES anges med bokföringens tecken (kredit negativt)
                res_lines.append(f"#RES {n} {knum} {ore_to_sie(_movement_ore(data, y, knum))}")
        for v in year_vers:
            ver_lines.append(f"#VER A {v.nummer} {_sie_date(v.datum)} \"{_sie_text(v.text)}\"")
            ver_lines.append("{")
            for r in data["rows_by_ver"][v.id]:
                ver_lines.append(f"#TRANS {r.konto_nummer} {{}} {ore_to_sie(r.debet_ore - r.kredit_ore)}")
            ver_lines.append("}")
    out += ib_lines + ub_lines + res_lines + ver_lines

    return _cp437_safe("\n".join(out) + "\n")


# ---------- CSV ----------

def render_csv_zip(data: dict, only_year: int | None = None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        rows = []
        ver_by_id = {v.id: v for v in data["verifikationer"]}
        for v in data["verifikationer"]:
            if only_year is not None and v.year != only_year:
                continue
            for r in data["rows_by_ver"][v.id]:
                rows.append([
                    v.nummer, v.year, v.datum.isoformat(), v.text,
                    r.konto_nummer, data["konton"][r.konto_nummer].namn,
                    ore_to_comma(r.debet_ore) if r.debet_ore else "",
                    ore_to_comma(r.kredit_ore) if r.kredit_ore else "",
                    r.moms_sats if r.moms_sats is not None else "",
                    ver_by_id[v.annulled_by_id].nummer if v.annulled_by_id else "",
                ])
        bio = io.StringIO()
        w = csv.writer(bio, delimiter=";", lineterminator="\n")
        w.writerow(["verifikationsnr", "ar", "datum", "text", "konto", "konto_namn",
                    "debet", "kredit", "moms_sats", "annullerad_av"])
        for rad in rows:
            _csv_rad(w, rad)
        z.writestr("verifikationsrader.csv", bio.getvalue())

        bio = io.StringIO()
        w = csv.writer(bio, delimiter=";", lineterminator="\n")
        w.writerow(["nummer", "namn", "klass", "moms_sats"])
        for knum in sorted(data["konton"]):
            k = data["konton"][knum]
            _csv_rad(w, [k.nummer, k.namn, k.klass, k.moms_sats if k.moms_sats is not None else ""])
        z.writestr("kontoplan.csv", bio.getvalue())

        bio = io.StringIO()
        w = csv.writer(bio, delimiter=";", lineterminator="\n")
        w.writerow(["namn", "konto", "ack_konto", "avskrivningskonto", "anskaffad",
                    "anskaffningsvarde", "livstid_manader", "avskrivet"])
        for a in data["assets"]:
            _csv_rad(w, [a.namn, a.konto_nummer, a.ack_konto_nummer, a.avskrivningskonto_nummer,
                         a.anskaffad.isoformat(), ore_to_comma(a.anskaffningsvarde_ore),
                         a.livstid_manader, ore_to_comma(a.avskrivet_ore)])
        z.writestr("anlaggningstillgangar.csv", bio.getvalue())
    return buf.getvalue()


# ---------- JSON ----------

def render_json(data: dict, only_year: int | None = None) -> str:
    org = data["org"]
    years = [only_year] if only_year is not None else data["all_years"]
    ver_by_id = {v.id: v for v in data["verifikationer"]}
    ar = []
    for y in years:
        vers = []
        for v in _year_verifikationer(data, y):
            vers.append({
                "nummer": v.nummer,
                "datum": v.datum.isoformat(),
                "text": v.text,
                "annullerad_av": ver_by_id[v.annulled_by_id].nummer if v.annulled_by_id else None,
                "rader": [
                    {
                        "konto": r.konto_nummer,
                        "debet_sek": ore_to_comma(r.debet_ore) if r.debet_ore else None,
                        "kredit_sek": ore_to_comma(r.kredit_ore) if r.kredit_ore else None,
                        "moms_sats": r.moms_sats,
                    }
                    for r in data["rows_by_ver"][v.id]
                ],
            })
        sparr = data["sparr"].get(y)
        ar.append({
            "year": y,
            "sparrat_at": sparr.isoformat() if sparr else None,
            "verifikationer": vers,
            "anlaggningstillgangar": [
                {
                    "namn": a.namn, "konto": a.konto_nummer, "ack_konto": a.ack_konto_nummer,
                    "avskrivningskonto": a.avskrivningskonto_nummer,
                    "anskaffad": a.anskaffad.isoformat(),
                    "anskaffningsvarde_sek": ore_to_comma(a.anskaffningsvarde_ore),
                    "livstid_manader": a.livstid_manader,
                    "avskrivet_sek": ore_to_comma(a.avskrivet_ore),
                }
                for a in data["assets"]
            ],
        })
    doc = {
        "schema": "saldoboken.export/v1",
        "org": {"namn": org.name, "orgnr": org.orgnr, "moms_period": org.moms_period},
        "exporterad_at": date.today().isoformat(),
        "ar": ar,
    }
    return json.dumps(doc, ensure_ascii=False, indent=1)
