"""Smart momsförslag på verifikationsrad.

Användarens flöde:
1. Skriv konto + belopp på raden.
2. Klicka "Moms" -> momsrutan visar netto/moms per sats och vilket momskonto
   som används (BAS: ingående 2641, utgående 2611/2621/2631 per sats).

Beräkningen återanvänder samma öre-matematik som services.expand_moms.
"""
from __future__ import annotations

from . import models
from .services import INGAENDE_MOMS_KONTO, MOMS_KONTON, MOMS_SATSER, UTGAENDE_MOMS_KONTO


def moms_konto_for(konto_nummer: int, sats: int = 25) -> int | None:
    """Rätt momskonto för ett kostnads-/intäktskonto (samma regel som expand_moms)."""
    if konto_nummer in MOMS_KONTON:
        return None  # redan ett momskonto
    if 3000 <= konto_nummer <= 3999:
        return UTGAENDE_MOMS_KONTO.get(sats, 2611)
    if 4000 <= konto_nummer <= 7999:
        return INGAENDE_MOMS_KONTO
    return None


def berakna(brutto_ore: int, sats: int) -> tuple[int, int]:
    """Brutto -> (netto, moms) med samma öre-heltalsmatematik som services.expand_moms."""
    netto = brutto_ore * 100 // (100 + sats)
    return netto, brutto_ore - netto


def ruta_data(konto: models.Konto | None, belopp_ore: int) -> dict:
    """Data till momsrutan: beräknade val för alla satser."""
    val = []
    if konto is not None and belopp_ore > 0:
        for sats in MOMS_SATSER:
            if sats == 0:
                continue
            netto, moms = berakna(belopp_ore, sats)
            val.append({"sats": sats, "netto_ore": netto, "moms_ore": moms,
                        "moms_konto": moms_konto_for(konto.nummer, sats)})
    return {"val": val}
