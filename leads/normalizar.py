"""Normalización de datos de contacto: teléfonos argentinos para WhatsApp (549...), emails y textos.

Se guarda todo normalizado para que el mismo lead no aparezca dos veces (ver conocimiento/17-datos-argentina.md).
"""

import re
import unicodedata

_EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}$")


class DatoInvalido(ValueError):
    """Un dato de contacto que no se pudo interpretar (el mensaje es apto para mostrar)."""


def telefono_ar(texto: str | None, pais_por_defecto: str = "54") -> str | None:
    """Devuelve el teléfono en formato WhatsApp internacional, solo dígitos.

    Argentina: 549 + área sin 0 + número sin 15 (13 dígitos). '011 15 5897-3378' -> '5491158973378'.
    Otros países: si viene con + o 00 y código distinto de 54, se deja tal cual (8 a 15 dígitos).
    Vacío -> None. Lo que no se puede interpretar -> DatoInvalido.
    """
    if texto is None or not str(texto).strip():
        return None
    crudo = str(texto).strip()
    internacional = crudo.startswith("+") or crudo.startswith("00")
    d = re.sub(r"\D", "", crudo)
    if d.startswith("00"):
        d = d[2:]
    if internacional and not d.startswith("54"):
        if 8 <= len(d) <= 15:
            return d
        raise DatoInvalido(f"Teléfono internacional con largo inválido: {crudo!r}")
    if pais_por_defecto != "54" and not d.startswith("54"):
        if 8 <= len(d) <= 15:
            return d if d.startswith(pais_por_defecto) else pais_por_defecto + d.lstrip("0")
        raise DatoInvalido(f"Teléfono con largo inválido: {crudo!r}")
    if d.startswith("54") and len(d) >= 12:
        d = d[2:]
        if d.startswith("9"):
            d = d[1:]
    d = d.removeprefix("0")
    if len(d) == 12:  # trae el 15 después del código de área (2, 3 o 4 dígitos)
        for k in (2, 3, 4):
            if d[k:k + 2] == "15":
                d = d[:k] + d[k + 2:]
                break
    # Ningún código de área argentino empieza con 1 salvo el 11: '15 5897-3378' es un celular SIN código de área.
    if len(d) != 10 or (d.startswith("1") and not d.startswith("11")):
        raise DatoInvalido(f"No pude interpretar el teléfono {crudo!r}: pedilo con código de área (ej. 11 5897-3378)")
    return "549" + d


def email(texto: str | None) -> str | None:
    """Minúsculas y sin espacios. Vacío -> None. Formato roto -> DatoInvalido.

    No se sacan los puntos de Gmail ni lo que va después de '+': son direcciones válidas y distintas para otros
    proveedores, y unificarlas podría mezclar dos personas.
    """
    if texto is None or not str(texto).strip():
        return None
    valor = unicodedata.normalize("NFC", str(texto)).strip().lower()
    if len(valor) > 254 or not _EMAIL.match(valor):
        raise DatoInvalido(f"Email inválido: {texto!r}")
    return valor


def nombre(texto: str | None, maximo: int = 80) -> str:
    """Colapsa espacios, saca caracteres de control y corta."""
    if not texto:
        return ""
    limpio = "".join(c for c in unicodedata.normalize("NFC", str(texto)) if unicodedata.category(c)[0] != "C")
    return " ".join(limpio.split())[:maximo]


def sin_acentos(texto: str) -> str:
    """'Córdoba Capital' -> 'cordoba capital' (para comparar zonas y palabras clave)."""
    base = unicodedata.normalize("NFKD", str(texto).casefold())
    return " ".join("".join(c for c in base if not unicodedata.combining(c)).split())


def texto_corto(texto: str | None, maximo: int = 500) -> str:
    return nombre(texto, maximo) if texto else ""
