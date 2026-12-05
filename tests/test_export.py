"""Export: SIE4/CSV/JSON enligt docs/feature-export-spec.md."""
import datetime as dt
import io
import json
import zipfile

import pytest

from app import export as exporter
from tests.helpers import get_org, seed_kontoplan


def _org(db):
    """Seeda kontoplan och returnera sessionen (house pattern)."""
    seed_kontoplan(db)
    return db


def _bok(db, org, datum, text, rader):
    from app.services import create_verifikation
    return create_verifikation(db, org.id, datum, text, rader)


def _seed_two_years(db, org):
    """År 1: försäljning + bank. År 2: kostnad + bank."""
    _bok(db, org, dt.date(2026, 3, 10), "försäljning", [
        {"konto_nummer": "3001", "debet": "", "kredit": "10000"},
        {"konto_nummer": "1930", "debet": "10000", "kredit": ""},
    ])
    _bok(db, org, dt.date(2027, 2, 1), "kontor", [
        {"konto_nummer": "6212", "debet": "500", "kredit": ""},
        {"konto_nummer": "1930", "debet": "", "kredit": "500"},
    ])


# ---------- ore_to_comma ----------

def test_ore_to_comma_formatting():
    assert exporter.ore_to_comma(123456) == "1234,56"
    assert exporter.ore_to_comma(5) == "0,05"
    assert exporter.ore_to_comma(-500) == "-5,00"
    assert exporter.ore_to_comma(0) == "0,00"
    assert exporter.ore_to_comma(-1) == "-0,01"


# ---------- SIE4 ----------

def test_sie4_huvud_och_konto(db_session):
    db = _org(db_session)
    org = get_org(db)
    _seed_two_years(db, org)
    text = exporter.render_sie4(exporter.collect(db, org.id))
    lines = text.splitlines()
    assert lines[0] == "#FLAGGA 0"
    assert "#FORMAT PC8" in lines and "#SIETYP 4" in lines
    assert "#ORGNR 5560000000" in lines          # utan bindstreck
    assert any(l.startswith('#KONTO 3001 "') for l in lines)
    assert any(l.startswith('#KONTO 1930 "') for l in lines)
    assert '#FNAMN "Test AB"' in lines


def test_sie4_ib_ub_res_och_rar(db_session):
    db = _org(db_session)
    org = get_org(db)
    _seed_two_years(db, org)
    text = exporter.render_sie4(exporter.collect(db, org.id))
    lines = text.splitlines()
    # SIE 4B: årsnr 0 = senaste året, -1 = året före; decimalpunkt
    assert lines.index("#RAR 0 20270101 20271231") < lines.index("#RAR -1 20260101 20261231")
    # 2026 (årsnr -1): IB 0, UB 10000 på bank (1930, balanskonto)
    assert "#IB -1 1930 0.00" in lines
    assert "#UB -1 1930 10000.00" in lines
    # 2027 (årsnr 0): IB = föregående års UB (full historik beaktas)
    assert "#IB 0 1930 10000.00" in lines
    assert "#UB 0 1930 9500.00" in lines
    # RES: resultatkonton med bokföringens tecken (intäkt/kredit negativt)
    assert "#RES -1 3001 -10000.00" in lines and "#RES 0 6212 500.00" in lines
    # inga IB/UB på resultatkonton
    assert not any(l.startswith(("#IB 0 3001", "#UB 0 3001", "#IB -1 3001", "#UB -1 3001")) for l in lines)
    # VER-rader balanserar: TRANS-summan per verifikation är noll (kontrollera via parse nedan)


def _parse_sie(text: str) -> dict:
    """Oberoende minimal parser för round-trip-oraklet (inte app-kod)."""
    ver, current = [], None
    for line in text.splitlines():
        if line.startswith("#VER"):
            current = {"trans": []}
            ver.append(current)
        elif line.startswith("#TRANS") and current is not None:
            parts = line.split()
            belopp = float(parts[3].replace(",", "."))
            current["trans"].append((int(parts[1]), belopp))
    return {"ver": ver}


def test_sie4_roundtrip_balans_och_summor(db_session):
    db = _org(db_session)
    org = get_org(db)
    _seed_two_years(db, org)
    data = exporter.collect(db, org.id)
    text = exporter.render_sie4(data)
    parsed = _parse_sie(text)
    assert len(parsed["ver"]) == 2
    # varje #VER summerar till noll
    for v in parsed["ver"]:
        assert abs(sum(b for _, b in v["trans"])) < 0.005
    # kontosaldo: 3001 = 10000 kr kredit, 1930 = 9950 kr debet
    saldo = {}
    for v in parsed["ver"]:
        for konto, belopp in v["trans"]:
            saldo[konto] = saldo.get(konto, 0.0) + belopp
    assert saldo[3001] == pytest.approx(-10000.0)
    assert saldo[1930] == pytest.approx(9500.0)


def test_sie4_encentring_cp437(db_session):
    db = _org(db_session)
    org = get_org(db)
    _bok(db, org, dt.date(2026, 3, 10), "försäljning åäö", [
        {"konto_nummer": "3001", "debet": "", "kredit": "100"},
        {"konto_nummer": "1930", "debet": "100", "kredit": ""},
    ])
    text = exporter.render_sie4(exporter.collect(db, org.id))
    encoded = text.encode("cp437")  # ska inte kasta
    assert "försäljning åäö".encode("cp437") in encoded


def test_sie4_enskilt_ar_far_ratt_ib(db_session):
    db = _org(db_session)
    org = get_org(db)
    _seed_two_years(db, org)
    # exportera ENDAST 2027: IB måste ändå räkna med 2026 års rörelser
    text = exporter.render_sie4(exporter.collect(db, org.id), only_year=2027)
    lines = text.splitlines()
    assert "#RAR 0 20270101 20271231" in lines
    ib = [l for l in lines if l.startswith("#IB 0 1930")]
    assert ib == ["#IB 0 1930 10000.00"]
    assert "#UB 0 1930 9500.00" in lines
    assert sum(1 for l in lines if l.startswith("#VER ")) == 1


# ---------- CSV ----------

def test_csv_zip_innehall(db_session):
    db = _org(db_session)
    org = get_org(db)
    _seed_two_years(db, org)
    blob = exporter.render_csv_zip(exporter.collect(db, org.id))
    z = zipfile.ZipFile(io.BytesIO(blob))
    assert set(z.namelist()) == {"verifikationsrader.csv", "kontoplan.csv",
                                 "anlaggningstillgangar.csv"}
    rows = z.read("verifikationsrader.csv").decode("utf-8").splitlines()
    assert rows[0].startswith("verifikationsnr;ar;datum;text;konto;konto_namn;debet;kredit;moms_sats;annullerad_av")
    assert len(rows) == 5  # header + 4 rader
    assert "10000,00" in rows[1] or "10000,00" in rows[2]
    # årfilter
    blob_2027 = exporter.render_csv_zip(exporter.collect(db, org.id), only_year=2027)
    rows_2027 = zipfile.ZipFile(io.BytesIO(blob_2027)).read("verifikationsrader.csv").decode().splitlines()
    assert len(rows_2027) == 3  # header + 2 rader
    assert all(r.split(";")[1] == "2027" for r in rows_2027[1:])


# ---------- JSON ----------

def test_json_schema_och_stability(db_session):
    db = _org(db_session)
    org = get_org(db)
    _seed_two_years(db, org)
    doc = json.loads(exporter.render_json(exporter.collect(db, org.id)))
    assert doc["schema"] == "saldoboken.export/v1"
    assert doc["org"]["namn"] == "Test AB"
    assert [a["year"] for a in doc["ar"]] == [2026, 2027]
    ar2026 = doc["ar"][0]
    assert ar2026["sparrat_at"] is None
    rad = ar2026["verifikationer"][0]["rader"][0]
    assert rad["konto"] == 3001 and rad["debet_sek"] is None and rad["kredit_sek"] == "10000,00"
    # dokumenterat schema: belopp är strängar med kommatecken, aldrig float
    for a in doc["ar"]:
        for v in a["verifikationer"]:
            for r in v["rader"]:
                for key in ("debet_sek", "kredit_sek"):
                    assert r[key] is None or isinstance(r[key], str)


def test_json_annullerad_refererar_lopnummer(db_session):
    db = _org(db_session)
    org = get_org(db)
    v1 = _bok(db, org, dt.date(2026, 3, 10), "fel bokning", [
        {"konto_nummer": "6230", "debet": "100", "kredit": ""},
        {"konto_nummer": "1930", "debet": "", "kredit": "100"},
    ])
    from app.services import annulera
    annulera(db, v1)
    doc = json.loads(exporter.render_json(exporter.collect(db, org.id)))
    vers = doc["ar"][0]["verifikationer"]
    assert vers[0]["annullerad_av"] == vers[1]["nummer"]
