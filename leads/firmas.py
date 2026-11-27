"""Verificación de firmas HMAC de cada fuente, siempre sobre el cuerpo CRUDO y comparando bytes con compare_digest.

- Meta (WhatsApp y Lead Ads): X-Hub-Signature-256: sha256=<hex(HMAC-SHA256(cuerpo, app_secret))>
- Typeform:                    Typeform-Signature:  sha256=<base64(HMAC-SHA256(cuerpo, secreto))>
- Formulario propio:           X-Firma: t=<unix>,v1=<hex(HMAC-SHA256(f"{t}.{cuerpo}", secreto))>
                               (con hora, para que una petición capturada no se pueda reenviar después)
"""

import base64
import hashlib
import hmac
from datetime import datetime

TOLERANCIA_SEGUNDOS = 300


def _hmac(secreto: str, datos: bytes) -> bytes:
    return hmac.new(secreto.encode(), datos, hashlib.sha256).digest()


def _comparar(recibida: str | None, esperada: str) -> bool:
    if not recibida:
        return False
    return hmac.compare_digest(recibida.strip().encode("utf-8", "replace"), esperada.encode())


def meta_valida(cuerpo: bytes, firma: str | None, app_secret: str) -> bool:
    if not app_secret:
        return False
    return _comparar(firma, "sha256=" + _hmac(app_secret, cuerpo).hex())


def typeform_valida(cuerpo: bytes, firma: str | None, secreto: str) -> bool:
    if not secreto:
        return False
    return _comparar(firma, "sha256=" + base64.b64encode(_hmac(secreto, cuerpo)).decode())


def firmar_formulario(cuerpo: bytes, secreto: str, momento: int) -> str:
    """Lo que tiene que calcular el sitio web del cliente (también lo usan las pruebas y la demo)."""
    return f"t={momento},v1=" + _hmac(secreto, f"{momento}.".encode() + cuerpo).hex()


def formulario_valida(cuerpo: bytes, firma: str | None, secreto: str, ahora: datetime) -> bool:
    if not secreto or not firma:
        return False
    partes = dict(p.split("=", 1) for p in firma.split(",") if "=" in p)
    t = partes.get("t", "")
    if not t.isdigit() or len(t) > 12:
        return False
    if abs(ahora.timestamp() - int(t)) > TOLERANCIA_SEGUNDOS:
        return False
    esperada = _hmac(secreto, f"{t}.".encode() + cuerpo).hex()
    return _comparar(partes.get("v1"), esperada)
