"""Bankimport: Handelsbanken xlsx + ICA csv -> obokförda bankrader (staging).

Patrån från karls bank-parse (https://github.com/vhsgreed/bank-parse):
enhetlig transaktionsdict + dedupe på (konto, datum, text, belopp, saldo).
Format igenkänns på innehåll, inte filändelse.

En bankrad är INTE en verifikation — den konteras senare (smart kontering /
manuellt), varvid verifikation_id sätts och raden försvinner ur obokfört-listan.
"""
from __future__ import annotations

import hashlib
import io
import itertools
import re
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import models


def _num(s: str | None) -> float:
    """ICA-stil: '-4,00 kr', '3 075,52 kr' -> float."""
    if not s:
        return 0.0
    s = str(s).replace("\xa0", " ").replace(" ", "").replace("kr", "").replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return 0.0


# Tak mot resursutmattning. Ett kalkylark kan deklarera radnummer 200 000 000
# utan att innehålla några rader: openpyxl materialiserar då allt upp dit
# (~20 MB minne per miljon rader) om man list():ar iteratorn. Ett arkiv med hög
# komprimering ger samma effekt med en liten fil.
MAX_BANKRADER = 20_000
MAX_ARK_RADER = 200_000        # rader vi ens tittar på per ark
MAX_BELOPP_ORE = 10**14        # 1 000 miljarder kronor


def parse_handelsbanken_xlsx(raw: bytes) -> list[dict]:
    """Handelsbankens reskontra-export: xlsx med 'Reskontradatum'-header.

    Konto-titlet hittas ovanför headern (personnummer-mönster), enligt bank-parse.
    """
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(raw), data_only=True, read_only=True)
    out: list[dict] = []
    for sn in wb.sheetnames:
        ws = wb[sn]
        # itertools.islice, inte list(): read_only-iteratorn är lat, men list()
        # tvingar fram varje rad upp till arkets deklarerade maxrad.
        rows = list(itertools.islice(ws.iter_rows(values_only=True), MAX_ARK_RADER))
        hdr_i = next((i for i, r in enumerate(rows) if r and r[0] == "Reskontradatum"), None)
        if hdr_i is None:
            continue
        kontonamn = None
        for r in rows[:hdr_i]:
            if kontonamn:
                break
            hit = None
            for c in r:
                if c and isinstance(c, str):
                    if re.search(r"\d{3} \d{3} \d{3}", c):
                        hit = c
                    elif hit is not None and c.strip():
                        hit += " " + c.strip()
            if hit:
                kontonamn = hit.strip()
        for r in rows[hdr_i + 1:]:
            if not r or not r[0]:
                continue
            if len(out) >= MAX_BANKRADER:
                raise ValueError(
                    f"Filen innehåller fler än {MAX_BANKRADER:,} rader. "
                    "Dela upp den per månad eller konto.".replace(",", " "))
            out.append({
                "source": "handelsbanken",
                "kontonamn": kontonamn or "Handelsbanken",
                "trans_datum": _as_date(r[1]),
                "text": str(r[2]).strip() if r[2] else "",
                "amount_ore": round(_num(r[3]) * 100),
                "balance_ore": round(_num(r[4]) * 100) if r[4] is not None else None,
            })
    wb.close()
    return out


def parse_ica_csv(raw: bytes) -> list[dict]:
    """ICA 'Kontohändelser': ;-separerad, svensk decimalomma, Datum;Text;Typ;Belopp;Saldo."""
    import csv as _csv

    text = raw.decode("utf-8-sig", errors="replace")
    out: list[dict] = []
    for r in _csv.reader(io.StringIO(text), delimiter=";"):
        if not r or not r[0] or r[0].strip().lower() == "datum":
            continue
        if len(r) < 4:
            continue
        out.append({
            "source": "ica",
            "kontonamn": "ICA Matkonto",
            "trans_datum": _as_date(r[0].strip()),
            "text": r[1].strip() + (f" ({r[2].strip()})" if len(r) > 2 and r[2].strip() else ""),
            "amount_ore": round(_num(r[3]) * 100),
            "balance_ore": round(_num(r[4]) * 100) if len(r) > 4 and r[4].strip() else None,
        })
    return out


def _as_date(v) -> date:
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    s = str(v).strip()
    for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y", "%Y%m%d"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"Okänt datumformat: {s!r}")


def detect_and_parse(filename: str, raw: bytes) -> list[dict]:
    """Välj parser utifrån innehåll (xlsx-zippad magic / ICA-header / HB-header)."""
    if raw[:2] == b"PK":  # xlsx är zip
        return parse_handelsbanken_xlsx(raw)
    head = raw[:400].decode("utf-8-sig", errors="replace").lower()
    if "reskontradatum" in head:
        return parse_handelsbanken_xlsx(raw)
    if "kontohändelser" in head or "datum;text" in head:
        return parse_ica_csv(raw)
    # fallback: prova ICA-parser (den avvisar headerlösa filer via datumkrav)
    rows = parse_ica_csv(raw)
    if rows:
        return rows
    raise ValueError(
        "Okänt bankfilformat: förväntar Handelsbanken-reskontra (xlsx) eller ICA-kontohändelser (csv)")


def _radhash(org_id: int, r: dict) -> str:
    payload = f"{org_id}|{r['kontonamn']}|{r['trans_datum']}|{r['text']}|{r['amount_ore']}|{r['balance_ore']}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _kontrollera_belopp(rows: list[dict]) -> None:
    """Ett belopp över MAX_BELOPP_ORE kan inte lagras som 64-bitars heltag och
    gav tidigare ett 500-fel först vid commit."""
    for r in rows:
        for nyckel in ("amount_ore", "balance_ore"):
            if abs(int(r.get(nyckel) or 0)) > MAX_BELOPP_ORE:
                raise ValueError(f"Orimligt belopp i filen: {r.get(nyckel)} öre")


def import_bank_rows(db: Session, org_id: int, rows: list[dict]) -> dict:
    """Spara rader som obokförda bankrader; dedupe mot befintliga hashar."""
    if len(rows) > MAX_BANKRADER:
        raise ValueError(f"Filen innehåller fler än {MAX_BANKRADER} rader. "
                         "Dela upp den per månad eller konto.")
    _kontrollera_belopp(rows)
    existing = set(db.scalars(
        select(models.BankRad.radhash).where(models.BankRad.organization_id == org_id)
    ))
    nya, dubbletter = [], 0
    for r in rows:
        h = _radhash(org_id, r)
        if h in existing:
            dubbletter += 1
            continue
        existing.add(h)
        nya.append(models.BankRad(
            organization_id=org_id,
            source=r["source"],
            kontonamn=r["kontonamn"],
            trans_datum=r["trans_datum"],
            text=r["text"],
            amount_ore=r["amount_ore"],
            balance_ore=r["balance_ore"],
            radhash=h,
        ))
    if nya:
        db.add_all(nya)
        db.commit()
    return {"importerade": len(nya), "dubbletter": dubbletter, "total": len(rows)}


def obokforda(db: Session, org_id: int) -> list[models.BankRad]:
    return list(db.scalars(
        select(models.BankRad)
        .where(models.BankRad.organization_id == org_id,
               models.BankRad.verifikation_id.is_(None))
        .order_by(models.BankRad.trans_datum, models.BankRad.id)
    ))
