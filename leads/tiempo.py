"""Fechas: siempre UTC con zona en la base ('2026-11-30T11:00:00Z'); la zona local solo para mostrar y reglas."""

from datetime import datetime, timezone

FORMATO = "%Y-%m-%dT%H:%M:%SZ"


def ahora_utc() -> datetime:
    return datetime.now(timezone.utc)


def a_texto(momento: datetime) -> str:
    if momento.tzinfo is None:
        raise ValueError("Fecha sin zona horaria: usar datetime con tzinfo")
    return momento.astimezone(timezone.utc).strftime(FORMATO)


def de_texto(texto: str) -> datetime:
    return datetime.strptime(texto, FORMATO).replace(tzinfo=timezone.utc)
