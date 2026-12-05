"""Nyckeltal-utdrag ur inlämnade årsredovisningar (Bolagsverket, iXBRL).

Vendrad kopia av utdragslagret i vhsgreed/swedish-company-financials-fresh
(tools/sample_report.py + src/main.py:s pars-lager), anpassad till stdlib-only
så att cubi inte behöver nya beroenden. Transporten är urllib i stället för
httpx; pars-lagret är identiskt. Om källrepot ändras: kontrollera att testerna
i tests/test_nyckeltal.py fortfarande pinnar beteendet (siffror, skalning,
tecken, period-sammanslagning, NOT FOUND-hederligheten).

Källa: Bolagsverkets "Värdefulla datamängder" — veckovisa batch-zip:ar. Här
läses bara varje zips central directory via HTTP range reads (fildelnings-
serven svarar `accept-ranges: bytes`), och bara matchande inre zipp:ar hämtas.
Heltäckande batchnedladdning är gigabyte; det här är ~15 s för två bolag.
"""
from __future__ import annotations

import html as html_mod
import io
import re
import struct
import urllib.parse
import urllib.request
import zipfile
import zlib
from concurrent.futures import ThreadPoolExecutor

BASE = "https://vardefulla-datamangder.bolagsverket.se/arsredovisningar-bulkfiler"
HEADERS = {
    # Tjänsten blockerar Pythons default-UA (Cloudflare 1010) — webbläsar-UA krävs.
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"),
}

# Nyckeltal i kalkylbladet, i brevets ordning. Varje siffror har sin
# kedja av koncept (första träff vinner; K2/K3/ESEF namnger olika).
COLUMNS = [
    ("organisationsnummer", ()),
    ("företag", ()),
    ("räkenskapsår", ()),
    ("omsättning", ("Nettoomsattning", "RorelseintakterLagerforandringarMm")),
    ("rörelseresultat", ("Rorelseresultat",)),
    ("resultat före skatt", ("ResultatForeSkatter", "ResultatForeSkatt",
                             "ResultatEfterFinansiellaPoster")),
    ("årets resultat", ("AretsResultat",)),
    ("eget kapital", ("SummaEgetKapital", "EgetKapitalIngattEgetKapital", "EgetKapital")),
    ("aktiekapital", ("Aktiekapital",)),
    ("kortfristiga skulder", ("KortfristigaSkulder",)),
    ("långfristiga skulder", ("LangfristigaSkulder",)),
    ("soliditet %", ("Soliditet",)),
    ("notering", ()),
]

# ---------------------------------------------------------------- pars-lager

CONTEXT_RE = re.compile(r'<xbrli:context id="([^"]+)"[^>]*>(.*?)</xbrli:context>', re.S | re.I)
FACT_RE = re.compile(r"<ix:nonfraction([^>]*)>(.*?)</ix:nonfraction>", re.S | re.I)
ATTR_RE = re.compile(r'([A-Za-z:]+)="([^"]*)"')
TITLE_RE = re.compile(r"<title>(.*?)</title>", re.S | re.I)

CONCEPT_MAP = {
    "Nettoomsattning": "revenue",
    "Rorelseresultat": "operatingProfit",
    "ResultatForeSkatter": "profitBeforeTax",
    "SkattPaAretsResultat": "tax",
    "AretsResultat": "netIncome",
    "SummaTillgangar": "totalAssets",
    "SummaEgetKapitalOchSkulder": "totalEquityAndLiabilities",
    "SummaEgetKapital": "equityTotal",
    "EgetKapitalIngattEgetKapital": "equity",
    "EgetKapital": "equity",
    "Soliditet": "solidityRatio",
    "Aktiekapital": "shareCapital",
    "AntalAnstallda": "employees",
    "Likvider": "cash",
    "LangfristigaSkulder": "longTermDebt",
    "KortfristigaSkulder": "shortTermDebt",
    "KortfristigaFordringar": "shortTermReceivables",
    "Lager": "inventory",
    "Rorelsekostnader": "operatingExpenses",
    "Bruttoresultat": "grossProfit",
    "RorelseintakterLagerforandringarMm": "operatingRevenue",
    "ResultatForeSkatt": "profitBeforeTax",
    "SummaTillgangarEnligtBalansrakning": "totalAssets",
    "AntalAnstalldaVidRakenskapsaretsSlut": "employees",
    "GenomsnittligtAntalAnstallda": "employees",
    "LikviderBank": "cash",
}

NON_NEGATIVE_FIELDS = {
    "shortTermDebt", "longTermDebt", "totalAssets", "totalEquityAndLiabilities",
    "cash", "inventory", "shareCapital", "employees", "shortTermReceivables",
}

PROMISED_FIELDS = [
    "revenue", "operatingProfit", "profitBeforeTax", "netIncome", "totalAssets",
    "equity", "solidityRatio", "shareCapital", "employees", "cash",
    "longTermDebt", "shortTermDebt",
]


def parse_number(raw: str, scale: str = "0", sign: str = ""):
    """Svenskt iXBRL-visningsvärde -> float (SEK), med scale/sign."""
    s = raw.replace("\xa0", "").replace(" ", "").strip()
    neg = s.startswith("(") and s.endswith(")")
    s = s.strip("()")
    s = s.replace("\u2212", "-")
    if "," in s and "." in s:
        s = s.replace(".", "").replace(",", ".")
    elif "," in s:
        s = s.replace(",", ".")
    s = re.sub(r"[^0-9.\-]", "", s)
    if not s or s in ("-", "."):
        return None
    try:
        v = float(s)
    except ValueError:
        return None
    # `sign="-"` betyder att elementets innehåll är storleken och värdet negativt.
    if sign == "-" or neg:
        v = -abs(v)
    try:
        v *= 10 ** int(scale or 0)
    except ValueError:
        pass
    return v


def parse_contexts(body: str) -> dict:
    out = {}
    for cid, cbody in CONTEXT_RE.findall(body):
        if "<xbrli:explicitmember" in cbody.lower():
            out[cid] = {"dimensioned": True}
            continue
        p = re.search(r"<xbrli:period>(.*?)</xbrli:period>", cbody, re.S | re.I)
        entry = {"dimensioned": False}
        if p:
            inst = re.search(r"<xbrli:instant>([^<]+)</xbrli:instant>", p.group(1), re.I)
            sd = re.search(r"<xbrli:startdate>([^<]+)</xbrli:startdate>", p.group(1), re.I)
            ed = re.search(r"<xbrli:enddate>([^<]+)</xbrli:enddate>", p.group(1), re.I)
            if inst:
                entry["instant"] = inst.group(1).strip()
            elif sd and ed:
                entry["start"] = sd.group(1).strip()
                entry["end"] = ed.group(1).strip()
        out[cid] = entry
    return out


def clean_name(raw: str) -> str:
    s = re.sub(r"\s+", " ", raw).strip()
    s = re.sub(r"^[\d\s\-]{8,}?\s*[-–:]\s*", "", s)
    s = re.sub(r"\s*[-–]\s*Årsredovisning.*$", "", s, flags=re.I)
    s = re.sub(r"\s*,?\s*\d{4}-\d{2}-\d{2}\s*[-–]\s*\d{4}-\d{2}-\d{2}\s*$", "", s)
    s = re.sub(r"\s*[-–]\s*\d{4}-\d{2}-\d{2}\s*$", "", s)
    return s.strip(" -,")


def parse_title(title: str):
    m = re.match(r"(\d{6}-\d{4}|\d{10}|\d{12})\s+(.*?)\s*-\s*Årsredovisning", title, re.I)
    if m:
        return m.group(1).replace("-", ""), clean_name(m.group(2))
    m = re.match(r"(\d{6}-\d{4}|\d{10}|\d{12})\s*[-–:]\s*(.+)$", title)
    if m:
        return m.group(1).replace("-", ""), clean_name(m.group(2))
    m = re.match(r"Årsredovisning\s+för\s+(.+?)\s*,?\s*(\d{6}-\d{4})?\s*$", title, re.I)
    if m:
        return ((m.group(2) or "").replace("-", "") or None), clean_name(m.group(1))
    return None, clean_name(title)


def parse_ixbrl(html_doc: str) -> dict:
    m = TITLE_RE.search(html_doc)
    title = html_mod.unescape(re.sub(r"\s+", " ", m.group(1)).strip()) if m else ""
    orgnr, name = parse_title(title)

    contexts = parse_contexts(html_doc)
    facts, series = [], {}
    for attrs, val in FACT_RE.findall(html_doc):
        a = dict(ATTR_RE.findall(attrs))
        concept = a.get("name", "").split(":")[-1]
        if not concept:
            continue
        ctx = contexts.get(a.get("contextRef", ""), {})
        v = parse_number(re.sub(r"<[^>]+>", "", val), a.get("scale", "0"), a.get("sign", ""))
        period = (f"{ctx.get('start')}/{ctx.get('end')}" if ctx.get("start")
                  else ctx.get("instant", ""))
        facts.append({
            "concept": concept, "value": v,
            "raw": re.sub(r"<[^>]+>", "", val).strip(),
            "unit": a.get("unitRef"), "period": period,
            "dimensioned": ctx.get("dimensioned", False),
        })
        if not ctx.get("dimensioned") and period and v is not None:
            series.setdefault(concept, {})[period] = v

    missing = [f for f in PROMISED_FIELDS
               if not any(CONCEPT_MAP.get(c) == f for c in series)]
    return {
        "orgnr": orgnr, "name": name,
        "series": series, "facts": facts,
        "figuresMissing": missing,
    }


# ------------------------------------------------------------- zips via range

EOCD_SIG = b"PK\x05\x06"
CD_SIG = b"PK\x01\x02"


def _http(url: str, byte_range: tuple[int, int] | None = None, method: str = "GET") -> bytes:
    headers = dict(HEADERS)
    if byte_range:
        headers["Range"] = f"bytes={byte_range[0]}-{byte_range[1]}"
    req = urllib.request.Request(url, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=180) as resp:
        return resp.read()


class RemoteBatch:
    """Central directory-access till ett fjärrzip via HTTP range reads."""

    def __init__(self, url: str):
        self.url = url
        self.entries: dict[str, tuple[int, int, int]] = {}  # namn -> (offset, csize, method)
        self._load_index()

    def _load_index(self):
        req = urllib.request.Request(self.url, headers=HEADERS, method="HEAD")
        with urllib.request.urlopen(req, timeout=60) as resp:
            size = int(resp.headers["content-length"])
        tail_len = min(size, 65557 + 64)  # EOCD kan bära 64KB kommentar
        tail = _http(self.url, (size - tail_len, size - 1))
        pos = tail.rfind(EOCD_SIG)
        if pos < 0:
            raise ValueError(f"ingen EOCD i {self.url}")
        (_, _, _, n_total, _, cd_size, cd_off, _) = struct.unpack("<4s4H2LH", tail[pos:pos + 22])
        if cd_off == 0xFFFFFFFF or cd_size == 0xFFFFFFFF:
            raise ValueError(f"zip64 i {self.url} stöds inte")
        cd = _http(self.url, (cd_off, cd_off + cd_size - 1))
        p, n = 0, 0
        while p + 46 <= len(cd) and cd[p:p + 4] == CD_SIG:
            (method, _, _, _, csize, _, nlen, elen, clen, _, _, _, loff) = struct.unpack(
                "<3H3L5H2L", cd[p + 10:p + 46])
            name = cd[p + 46:p + 46 + nlen].decode("utf-8", "replace")
            self.entries[name] = (loff, csize, method)
            p += 46 + nlen + elen + clen
            n += 1
        if n != n_total:
            raise ValueError(f"central directory {n} != {n_total} poster i {self.url}")

    def read_entry(self, name: str) -> bytes:
        loff, csize, method = self.entries[name]
        hdr = _http(self.url, (loff, loff + 29))
        if hdr[:4] != b"PK\x03\x04":
            raise ValueError(f"trasig lokal header för {name}")
        nlen, elen = struct.unpack("<HH", hdr[26:30])
        data_off = loff + 30 + nlen + elen
        raw = _http(self.url, (data_off, data_off + csize - 1))
        if method == 0:
            return raw
        if method == 8:
            return zlib.decompress(raw, -15)
        raise ValueError(f"komprimeringsmetod {method} stöds inte för {name}")


_ENTRY_RE = re.compile(r"(\d{10,12})_(\d{4}-\d{2}-\d{2})\.zip$")


def _scan_one(url: str, wanted: set[str], log) -> list:
    records = []
    try:
        batch = RemoteBatch(url)
        matches = []
        for name in batch.entries:
            m = _ENTRY_RE.match(name.split("/")[-1])
            if m and m.group(1) in wanted:
                matches.append((name, m.group(1), m.group(2)))
        inners = [(name, orgnr, pe, batch.read_entry(name)) for name, orgnr, pe in matches]
    except Exception as e:
        log(f"  ! {url.rsplit('/', 1)[-1]}: {e}")
        return records
    for name, orgnr, period_end, inner in inners:
        try:
            z = zipfile.ZipFile(io.BytesIO(inner))
            doc = next((n for n in z.namelist()
                        if n.lower().endswith((".xhtml", ".html", ".htm"))), None)
            if not doc:
                continue
            parsed = parse_ixbrl(z.read(doc).decode("utf-8", errors="replace"))
        except Exception as e:
            log(f"  ! {name}: parsfel: {e}")
            continue
        if not any(parsed["series"]):
            log(f"  ! {name}: noll härledbara nyckeltal — skickas inte")
            continue
        records.append({
            "orgnr": orgnr, "periodEnd": period_end, "name": parsed["name"],
            "series": parsed["series"], "figuresMissing": parsed["figuresMissing"],
            "source": url,
        })
        log(f"  + {orgnr} {parsed['name'][:40]} ({period_end})")
    return records


def samla(wanted: set[str], max_batches: int = 1500, log=print) -> tuple[dict, list]:
    """Gå batchar nyförst i parallella grupper; stanna när alla orgnr har träff.
    Returnerar (rapporter_per_orgnr, scannade_batchar)."""
    keys, marker = [], None
    while True:
        params = {"prefix": "arsredovisningar/", "delimiter": "\\"}
        if marker:
            params["marker"] = marker
        body = _http(f"{BASE}?{urllib.parse.urlencode(params)}").decode("utf-8", "replace")
        keys += re.findall(r"<Key>([^<]+)</Key>", body)
        m = re.findall(r"<NextMarker>([^<]+)</NextMarker>", body)
        marker = m[0] if m else None
        if not marker:
            break
    keys = [k for k in keys if k.lower().endswith(".zip")]
    keys.reverse()

    found: dict[str, list] = {}
    scanned = []
    with ThreadPoolExecutor(max_workers=12) as pool:
        for i in range(0, min(len(keys), max_batches), 12):
            if all(o in found for o in wanted):
                break
            group = keys[i:i + 12]
            log(f"  scannar batchar {i + 1}–{i + len(group)} ({len(found)}/{len(wanted)} funna)")
            for fut in [pool.submit(_scan_one, f"{BASE}/{k}", wanted, log) for k in group]:
                for rec in fut.result():
                    found.setdefault(rec["orgnr"], []).append(rec)
            scanned += group
    return found, scanned


# ------------------------------------------------------------------ utdata

def rader(found: dict) -> list[dict]:
    """En rad per bolag × räkenskapsår, nyårst först per balans- och
    resultaträkningens perioder slås samma på periodens SLUT."""
    rows = []
    for orgnr, reports in sorted(found.items()):
        ends: dict[str, dict[str, float]] = {}
        for rep in reports:  # nyaste först
            for concept, periods in rep["series"].items():
                for period, v in periods.items():
                    if v is None:
                        continue
                    cell = ends.setdefault(period.split("/")[-1], {})
                    if concept not in cell:
                        cell[concept] = v
        name = reports[0]["name"] or ""
        for end in sorted(ends, reverse=True):
            cell = ends[end]
            row = {"organisationsnummer": orgnr, "företag": name, "räkenskapsår": end}
            notes = []
            for label, concepts in COLUMNS:
                if not concepts:
                    continue
                v = None
                for concept in concepts:
                    v = cell.get(concept)
                    if v is not None:
                        if (label == "resultat före skatt"
                                and concept == "ResultatEfterFinansiellaPoster"):
                            notes.append("resultat före skatt = resultat efter "
                                         "finansiella poster (K2)")
                        if (label == "omsättning"
                                and concept == "RorelseintakterLagerforandringarMm"):
                            notes.append("omsättning = rörelseintäkter")
                        break
                if label == "soliditet %" and v is not None:
                    v = round(100 * v, 1) if abs(v) <= 1.5 else round(v, 1)
                row[label] = v
            row["notering"] = "; ".join(dict.fromkeys(notes))
            rows.append(row)
    return rows


def bygg_xlsx(rows: list[dict], meta: dict) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Nyckeltal"
    headers = [c for c, _ in COLUMNS]
    ws.append(headers)
    for cell in ws[1]:
        cell.font = Font(bold=True)
    for row in rows:
        ws.append([row.get(h) for h in headers])
    for i, h in enumerate(headers, 1):
        width = max([len(h) + 2] + [len(str(r.get(h, ""))) + 2 for r in rows])
        ws.column_dimensions[get_column_letter(i)].width = min(width, 42)
    for i, (h, _) in enumerate(COLUMNS, 1):
        if h not in ("organisationsnummer", "företag", "räkenskapsår", "notering"):
            for cell in ws[get_column_letter(i)][1:]:
                cell.number_format = "#,##0"
    ws.freeze_panes = "A2"

    ws2 = wb.create_sheet("Källa")
    ws2.append(["Nyckeltal ur inlämnade årsredovisningar (Bolagsverket, iXBRL)"])
    ws2["A1"].font = Font(bold=True)
    ws2.append(["Riktiga siffror ur de bokslut bolagen faktiskt lämnat in, inga uppskattningar."])
    ws2.append([])
    for k, v in meta.items():
        ws2.append([k, v])

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
