"""Extracción por reglas (sin IA): montos ('150 lucas', '$ 1.200.000', '1,5 palos'), urgencia, zona y necesidad.

Se usa para: normalizar lo que llega del formulario, la IA falsa, y como respaldo cuando la IA real falla.
"""

import re

from .negocio import Negocio
from .normalizar import sin_acentos

CAMPOS = ("necesidad", "zona", "urgencia", "presupuesto")
PREGUNTAS = {
    "necesidad": "¿Qué necesitás? Por ejemplo: instalación, reparación o mantenimiento.",
    "zona": "¿En qué barrio o localidad sería?",
    "urgencia": "¿Para cuándo lo necesitás? (esta semana, este mes, sin apuro)",
    "presupuesto": "¿Tenés un presupuesto aproximado en mente? Si todavía no lo sabés, no hay problema.",
}

_MULTIPLICADORES = {"mil": 1_000, "k": 1_000, "luca": 1_000, "lucas": 1_000, "millon": 1_000_000,
                    "millones": 1_000_000, "palo": 1_000_000, "palos": 1_000_000}
_NUMERO = re.compile(r"(\d{1,3}(?:[.\s]\d{3})+|\d+(?:[.,]\d+)?)\s*(mil|k|lucas?|millon(?:es)?|palos?)?\b")
_USD = re.compile(r"\b(usd|u\$s|us\$|dolares|dolar|verdes)\b|u\$s|us\$")
_PALABRAS_DINERO = re.compile(r"\$|\b(pesos|mil|lucas?|palos?|millon(?:es)?|presupuesto|usd|dolares?|ars)\b")
_NO_SABE = re.compile(r"\b(no se|ni idea|no tengo (idea|presupuesto)|depende|a definir|lo que salga|no lo se|no sabria)\b")

_URGENCIA = (
    ("baja", re.compile(r"\b(no es urgente|sin urgencia|sin apuro|no hay apuro|no tengo apuro|mas adelante|"
                        r"el ano que viene|proximo ano|averiguando|cotizando|comparando|no se cuando|tranqui)\b")),
    ("alta", re.compile(r"\b(urgente|urgencia|hoy|manana|esta semana|cuanto antes|lo antes posible|ya mismo|"
                        r"inmediato|ahora mismo|lo antes que se pueda|asap)\b|^ya\W*$")),
    ("media", re.compile(r"\b(este mes|proximas semanas|semana que viene|proxima semana|15 dias|quince dias|"
                         r"proximo mes|mes que viene|en un mes|en unas semanas|antes de fin de mes|antes del verano)\b")),
)


def monto(texto: str) -> tuple[int | None, str | None]:
    """('$ 150.000' -> (150000, 'ARS'), '500 dolares' -> (500, 'USD'), '150 lucas' -> (150000, 'ARS')).

    Un número chico sin multiplicador (ej. '200') es ambiguo ('¿200 pesos o 200 mil?'): devuelve (None, None).
    Con un rango ('entre 100 y 200 mil') toma el valor más alto y aplica el multiplicador a los dos.
    """
    limpio = sin_acentos(texto)
    moneda = "USD" if _USD.search(limpio) else "ARS"
    valores = []
    encontrados = list(_NUMERO.finditer(limpio))
    multiplicador_final = next((m.group(2) for m in reversed(encontrados) if m.group(2)), None)
    for m in encontrados:
        crudo, mult = m.group(1), m.group(2) or (multiplicador_final if len(encontrados) > 1 else None)
        if re.fullmatch(r"\d{1,3}(?:[.\s]\d{3})+", crudo):
            numero = float(re.sub(r"[.\s]", "", crudo))
        else:
            numero = float(crudo.replace(",", "."))
        if mult:
            numero *= _MULTIPLICADORES[mult]
        elif numero < 1000 and moneda == "ARS":
            continue
        valores.append(int(round(numero)))
    if not valores:
        return None, None
    return max(valores), moneda


def urgencia(texto: str) -> str | None:
    limpio = sin_acentos(texto)
    for nivel, patron in _URGENCIA:
        if patron.search(limpio):
            return nivel
    return None


def extraer(texto: str, negocio: Negocio, preguntando: str | None = None) -> dict:
    """Datos que se pueden sacar de un mensaje. `preguntando` = el campo que se le preguntó recién al lead:
    si la respuesta no encaja en ningún patrón, se toma como respuesta a esa pregunta."""
    datos: dict = {}
    texto = (texto or "").strip()
    if not texto:
        return datos
    limpio = sin_acentos(texto)
    if negocio.servicio_de(texto):
        datos["necesidad"] = texto[:200]
    zona = negocio.zona_de(texto)
    if zona:
        datos["zona"] = zona
    nivel = urgencia(texto)
    if nivel:
        datos["urgencia"] = nivel
    if preguntando == "presupuesto" or _PALABRAS_DINERO.search(limpio):
        valor, moneda = monto(texto)
        if valor:
            datos.update(presupuesto_monto=valor, presupuesto_moneda=moneda, presupuesto_texto=texto[:120])
        elif _NO_SABE.search(limpio) and preguntando == "presupuesto":
            datos["presupuesto_texto"] = "no sabe"
        elif preguntando == "presupuesto":
            datos["presupuesto_texto"] = texto[:120]
    if preguntando == "necesidad" and "necesidad" not in datos:
        datos["necesidad"] = texto[:200]
    if preguntando == "zona" and "zona" not in datos:
        datos["zona"] = texto[:60]
    if preguntando == "urgencia" and "urgencia" not in datos and _NO_SABE.search(limpio):
        datos["urgencia"] = "baja"
    return datos


def faltantes(datos: dict) -> list[str]:
    falta = []
    if not datos.get("necesidad"):
        falta.append("necesidad")
    if not datos.get("zona"):
        falta.append("zona")
    if not datos.get("urgencia"):
        falta.append("urgencia")
    if not datos.get("presupuesto_monto") and not datos.get("presupuesto_texto"):
        falta.append("presupuesto")
    return falta


def desde_formulario(campos: dict, negocio: Negocio) -> dict:
    """Convierte las respuestas de un formulario (servicio, zona, presupuesto, urgencia) a los datos del lead."""
    datos: dict = {}
    if campos.get("necesidad"):
        datos["necesidad"] = str(campos["necesidad"])[:200]
    if campos.get("zona"):
        datos["zona"] = negocio.zona_de(str(campos["zona"])) or str(campos["zona"])[:60]
    if campos.get("urgencia"):
        nivel = urgencia(str(campos["urgencia"]))
        if nivel:
            datos["urgencia"] = nivel
    if campos.get("presupuesto") not in (None, ""):
        crudo = str(campos["presupuesto"])
        valor, moneda = monto(crudo if not crudo.isdigit() else f"$ {crudo}")
        if valor:
            datos.update(presupuesto_monto=valor, presupuesto_moneda=moneda)
        datos["presupuesto_texto"] = crudo[:120]
    return datos
