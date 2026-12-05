"""Smart kontering v1: förslag baserade på historik, med källor.

Tre källor, i prioritetsordning:
1. Historik: samma/nära motpartstext har bokförts mot konto X förr
   ("du har bokfört detta mot 6213 fem gånger tidigare").
2. Kontoplan-namnmatchning: texten innehåller ord från kontonamnet
   ("telefoni" -> 6212 "Telefoni och teleabonnemang").
3. Momsmönster: kontot har historiskt alltid momssats Y.

Alla förslag är förslag — användaren godkänner aldrig automatiskt.
Före smart kontering kopplar vi in kb-reglerna (docs/kb) som källa 0.
"""
from __future__ import annotations

import re
from collections import Counter

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import models

_STOP = set("""och att för på i till med av som en ett är den det de
kr faktura betalning bankkonto bank plusgiro datum nr""".split())


def _tokens(text: str) -> set[str]:
    # bara de första 500 tecknen: texten kan komma från en importerad bankfil
    return {
        t for t in re.findall(r"[a-zåäöé]{3,}", (text or "")[:500].lower())
        if t not in _STOP
    }


# Vardagsord som inte står i BAS kontonamn, men som folk skriver i verifikationstexten.
# Källa anges som "kontoplan (synonym)" i förklaringen så att förslaget går att granska.
SYNONYMER: dict[str, tuple[int, ...]] = {
    "telefon": (6212, 6211, 6210), "telefoni": (6212, 6211, 6210),
    "mobil": (6212,), "abonnemang": (6212, 6230),
    "internet": (6230,), "bredband": (6230,), "fiber": (6230,),
    "el": (5310, 5020), "ström": (5310, 5020), "elräkning": (5310, 5020),
    "hyra": (5010, 5210), "lokalhyra": (5010,),
    "städ": (5060,), "städning": (5060,),
    "porto": (6250,), "frimärke": (6250,), "frakt": (5710,),
    "dator": (5410, 1250), "datorer": (5410, 1250), "skärm": (5410,),
    "programvara": (5420,), "licens": (5420, 6910), "saas": (5420,),
    "mjukvara": (5420,), "prenumeration": (5420, 6970),
    "bensin": (5611,), "diesel": (5611,), "drivmedel": (5611,), "tankning": (5611,),
    "parkering": (5619,), "trängselskatt": (5616,),
    "tåg": (5810,), "flyg": (5810,), "taxi": (5810,), "buss": (5810,), "biljett": (5810,),
    "hotell": (5831,), "boende": (5831,),
    "lunch": (6071, 7631), "middag": (6071,), "fika": (7631,), "kaffe": (7631, 5460),
    "annons": (5910,), "annonsering": (5910,), "reklam": (5910, 5930),
    "revisor": (6420,), "redovisning": (6530,), "bokföring": (6530,),
    "konsult": (6550,), "jurist": (6580,), "advokat": (6580,),
    "försäkring": (6310,), "bankavgift": (6570,), "bankavgifter": (6570,),
    "kontorsmaterial": (6110,), "kontorsmateriel": (6110,), "papper": (6110,),
    "utbildning": (7610,), "kurs": (7610,), "friskvård": (7620,),
    "lön": (7210, 7010), "löner": (7210, 7010), "arbetsgivaravgift": (7510,),
    "ränta": (8410, 8311), "amortering": (2350,),
    "skattekonto": (1630,), "moms": (2650,),
}


# /org/suggest anropas medan användaren skriver. Utan tak läses hela huvudboken
# vid varje tangenttryckning: 5 000 verifikationer tog 2 sekunder och 700 MB.
# De senaste verifikationerna är dessutom de mest relevanta för ett förslag.
MAX_HISTORIK = 500
MAX_TOKEN_PER_TEXT = 40


def _history_patterns(db: Session, org_id: int) -> list[dict]:
    """En rad per (text-tokens, konto): aggregatora över bokförda verifikationer.

    Returnerar [{tokens, konto, namn, moms, count}] — count = antal gånger
    kombinationen setts. Annullerade verifikationer räknas inte.
    """
    vers = db.scalars(
        select(models.Verifikation)
        .where(
            models.Verifikation.organization_id == org_id,
            models.Verifikation.annulled_by_id.is_(None),
        )
        .order_by(models.Verifikation.id.desc())
        .limit(MAX_HISTORIK)
    ).all()
    kombinationer: Counter = Counter()
    moms_per_konto: dict[int, Counter] = {}
    namn: dict[int, str] = {}
    for v in vers:
        vt = set(sorted(_tokens(v.text))[:MAX_TOKEN_PER_TEXT])
        for r in v.rader:
            namn[r.konto_nummer] = r.konto.namn if r.konto else str(r.konto_nummer)
            if r.moms_sats is not None:
                moms_per_konto.setdefault(r.konto_nummer, Counter())[r.moms_sats] += 1
            # matcha på delmängd: varje token i texten registreras med kontot
            for t in vt:
                kombinationer[(t, r.konto_nummer)] += 1
    out = []
    for (t, kn), count in kombinationer.items():
        moms = None
        if moms_per_konto.get(kn):
            moms, _ = moms_per_konto[kn].most_common(1)[0]
            if moms_per_konto[kn][moms] < count / 2:
                moms = None  # ej dominerande mönster
        out.append({"token": t, "konto": kn, "namn": namn.get(kn, str(kn)),
                    "moms": moms, "count": count})
    return out


def forslag(db: Session, org_id: int, text: str) -> list[dict]:
    """Rankade förslag för en motpart/beskrivning.

    Varje förslag: {konto, namn, moms_sats, kalla, forklaring, score}.
    Max 5. Score = enkel viktning: historikträffar väger mest, sedan
    kontonamnsöverlapp. Källor namnges alltid.
    """
    if not (text or "").strip():
        return []
    tokens = _tokens(text)
    if not tokens:
        return []
    patterns = _history_patterns(db, org_id)

    score: dict[int, dict] = {}

    def add(konto: int, namn: str, moms, kalla: str, forklaring: str, points: float):
        s = score.setdefault(konto, {"konto": konto, "namn": namn,
                                     "moms_sats": None, "kallor": [], "score": 0.0})
        s["score"] += points
        s["kallor"].append(f"{kalla}: {forklaring}")
        if moms is not None and s["moms_sats"] is None:
            s["moms_sats"] = moms

    # 1. historik: token -> konto-träffar
    for p in patterns:
        if p["token"] in tokens and p["count"] >= 1:
            add(p["konto"], p["namn"], p["moms"], "historik",
                f"'{p['token']}' har bokförts mot {p['konto']} {p['count']} ggr",
                10.0 + p["count"])

    # 2. kontonamnsöverlapp
    from .db import synliga_konton
    konton = list(db.scalars(select(models.Konto).where(synliga_konton(org_id))))
    for k in konton:
        knam_tokens = _tokens(k.namn)
        overlap = knam_tokens & tokens
        if overlap:
            add(k.nummer, k.namn, k.moms_sats, "kontoplan",
                f"texten matchar kontonamnet ({', '.join(sorted(overlap))})",
                3.0 * len(overlap))

    # 3. synonymer: vardagsord -> BAS-konto (0,5 poäng lägre än direkt namnmatch)
    kontonamn = {k.nummer: k.namn for k in konton}
    for t in tokens:
        for i, kn in enumerate(SYNONYMER.get(t, ())):
            if kn in kontonamn:
                add(kn, kontonamn[kn], None, "kontoplan (synonym)",
                    f"'{t}' bokförs normalt på {kn} {kontonamn[kn]}", 2.5 - 0.5 * i)

    rankade = sorted(score.values(), key=lambda s: -s["score"])[:5]
    for s in rankade:
        s["kallor"] = s["kallor"][:2]  # håll förklaringen kort i UI
    return rankade
