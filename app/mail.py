"""Utgående e-post.

Med BOKFOR_SMTP_HOST satt skickas brev via SMTP med STARTTLS. Utan det skrivs
brevet till loggen och läggs i `UTKORG`, så att hela flödet (verifiering,
återställning, inbjudan) går att prova lokalt och i testerna utan leverantör.

Val av leverantör är fortfarande öppet. Välj en som behandlar data inom EU
(GDPR) och som stöder SPF/DKIM för saldoboken.se — annars hamnar
återställningslänkarna i skräpposten.
"""
from __future__ import annotations

import logging
import smtplib
from email.message import EmailMessage
from email.utils import make_msgid

from .config import get_settings

log = logging.getLogger("saldoboken.mail")

# Brev som "skickats" utan SMTP. Testerna läser härifrån; begränsad längd så att
# en långlivad utvecklingsserver inte växer obegränsat.
UTKORG: list[dict] = []
_MAX_UTKORG = 200

_SIGNATUR = """

--
Saldoboken
Det här brevet skickades automatiskt. Svara inte på det.
Om du inte känner igen det kan du bortse från det.
"""


def skicka(till: str, amne: str, text: str) -> None:
    """Skicka ett brev i klartext. Kastar aldrig: ett misslyckat utskick loggas
    men får inte fälla det flöde som begärde det."""
    s = get_settings()
    kropp = text.rstrip() + _SIGNATUR
    if not s.smtp_host:
        UTKORG.append({"till": till, "amne": amne, "text": kropp})
        del UTKORG[:-_MAX_UTKORG]
        log.warning("E-post (ingen SMTP konfigurerad) till %s: %s\n%s", till, amne, kropp)
        return
    msg = EmailMessage()
    msg["From"] = s.mail_from
    msg["To"] = till
    msg["Subject"] = amne
    msg["Message-ID"] = make_msgid(domain="saldoboken.se")
    msg.set_content(kropp)
    try:
        with smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=20) as smtp:
            smtp.starttls()
            if s.smtp_user:
                smtp.login(s.smtp_user, s.smtp_password)
            smtp.send_message(msg)
    except Exception:
        log.exception("Kunde inte skicka e-post till %s (%s)", till, amne)


def lank(sokvag: str) -> str:
    """Absolut länk för e-post. Bygger alltid på BOKFOR_BASE_URL."""
    return get_settings().base_url + sokvag


def skicka_med_bilaga(till: str, amne: str, text: str, filnamn: str, data: bytes,
                      innehallstyp: str = "application/octet-stream",
                      avsant: str | None = None) -> bool:
    """Skicka ett brev med en bilaga. Kastar aldrig — men RETURNERAR False när
    transporten avvisade brevet, så att köarbetaren kan markera beställningen
    som felaktig i stället för att låtsas att allt gick bra.

    Transport i prioritetsordning: Resend-API:t om BOKFOR_RESEND_KEY är satt
    (bilagor stöds, leveranshändelser kan läsas av API:t), annars SMTP om
    konfigurerat, annars utkorgen (utveckling/test)."""
    import base64
    import json
    import urllib.request

    s = get_settings()
    kropp = text.rstrip() + _SIGNATUR
    from_ = avsant or s.mail_from

    if s.resend_key:
        payload = json.dumps({
            "from": from_, "to": [till], "subject": amne, "text": kropp,
            "attachments": [{
                "filename": filnamn,
                "content": base64.b64encode(data).decode("ascii"),
                "content_type": innehallstyp,
            }],
        }).encode("utf-8")
        req = urllib.request.Request(
            "https://api.resend.com/emails", data=payload,
            # Cloudflare blockerar Pythons default-UA med 1010 — webbläsar-UA krävs.
            headers={"Authorization": f"Bearer {s.resend_key}",
                     "Content-Type": "application/json",
                     "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) saldobok-mail/1.0"},
            method="POST")
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                log.info("Brev med bilaga till %s via Resend: %s", till,
                         json.loads(resp.read()).get("id"))
            return True
        except Exception:
            log.exception("Kunde inte skicka brev till %s via Resend (%s)", till, amne)
            return False

    if s.smtp_host:
        msg = EmailMessage()
        msg["From"] = from_
        msg["To"] = till
        msg["Subject"] = amne
        msg["Message-ID"] = make_msgid(domain="saldoboken.se")
        msg.set_content(kropp)
        msg.add_attachment(data, maintype=innehallstyp.split("/")[0],
                           subtype=innehallstyp.split("/")[-1], filename=filnamn)
        try:
            with smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=20) as smtp:
                smtp.starttls()
                if s.smtp_user:
                    smtp.login(s.smtp_user, s.smtp_password)
                smtp.send_message(msg)
            return True
        except Exception:
            log.exception("Kunde inte skicka e-post till %s (%s)", till, amne)
            return False

    UTKORG.append({"till": till, "amne": amne, "text": kropp,
                   "bilaga": filnamn, "bilaga_storlek": len(data)})
    del UTKORG[:-_MAX_UTKORG]
    log.warning("E-post med bilaga (ingen transport konfigurerad) till %s: %s (%s, %d byte)",
                till, amne, filnamn, len(data))
    return True
