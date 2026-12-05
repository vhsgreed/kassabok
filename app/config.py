"""Application configuration (dev/prod via environment)."""
from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    app_name: str = "Saldoboken"
    secret_key: str = os.environ.get("BOKFOR_SECRET_KEY", "dev-secret-change-me")
    database_url: str = os.environ.get(
        "BOKFOR_DATABASE_URL", "sqlite:///./bokfor.db"
    )
    env: str = os.environ.get("BOKFOR_ENV", "dev")  # dev | prod
    session_cookie: str = "bokfor_session"
    session_max_age: int = 60 * 60 * 24 * 14  # 14 days
    beta_invite_code: str = os.environ.get("BOKFOR_BETA_INVITE_CODE", "")  # tomt = öppen registrering
    # Namnet på det huvud som bär besökarens riktiga IP (t.ex. "cf-connecting-ip").
    # Sätts BARA när en proxy garanterat skriver över det — annars kan vem som
    # helst kringgå inloggningsspärren genom att skicka huvudet själv.
    trusted_ip_header: str = os.environ.get("BOKFOR_TRUSTED_IP_HEADER", "")
    # Adressen i länkar i e-post (verifiering, återställning, inbjudan). Tas
    # ALDRIG från Host-huvudet: då kan en angripare begära en återställning för
    # någon annans konto och få länken att peka på sin egen server.
    base_url: str = os.environ.get("BOKFOR_BASE_URL", "http://localhost:8000").rstrip("/")
    # E-post. Utan BOKFOR_SMTP_HOST skrivs breven till loggen (utveckling).
    smtp_host: str = os.environ.get("BOKFOR_SMTP_HOST", "")
    smtp_port: int = int(os.environ.get("BOKFOR_SMTP_PORT", "587"))
    smtp_user: str = os.environ.get("BOKFOR_SMTP_USER", "")
    smtp_password: str = os.environ.get("BOKFOR_SMTP_PASSWORD", "")
    mail_from: str = os.environ.get("BOKFOR_MAIL_FROM", "Saldoboken <noreply@saldoboken.se>")
    # Resend (api.resend.com). När nyckeln är satt går bilagor och nyckeltalsbrev
    # via Resend-API:t (samma SPF/DKIM-signerade väg som utskickskampanjen).
    # Begränsad "send only"-nyckel räcker — aldrig en nyckel med läsrättigheter.
    resend_key: str = os.environ.get("BOKFOR_RESEND_KEY", "")
    # Avsändare för nyckeltalsbrevet: samma person som kallbrevet så tråden
    # hänger ihop för mottagaren.
    nyckeltal_from: str = os.environ.get("BOKFOR_NYCKELTAL_FROM", "Karl Sundström <karl@saldoboken.se>")


def get_settings() -> Settings:
    s = Settings()
    if s.env == "prod" and s.secret_key == "dev-secret-change-me":
        raise RuntimeError(
            "BOKFOR_SECRET_KEY saknas: produktion vägrar starta med dev-fallbacken"
        )
    return s


def is_prod(settings: Settings | None = None) -> bool:
    return (settings or get_settings()).env == "prod"
