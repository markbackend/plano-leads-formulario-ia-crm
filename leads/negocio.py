"""Datos del negocio (negocio.json) y puntaje del lead.

La IA EXTRAE los datos (necesidad, presupuesto, urgencia, zona); el PUNTAJE lo calcula este módulo con reglas
fijas y explicables. Así el puntaje no depende de lo que "opine" la IA ni se puede manipular escribiéndole al bot.
"""

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from .normalizar import sin_acentos


class ErrorNegocio(ValueError):
    pass


@dataclass(frozen=True)
class Opcion:
    """Un servicio o una zona: nombre principal y sinónimos ('CABA|Capital Federal')."""
    nombre: str
    alias: tuple[str, ...]

    def coincide(self, texto: str) -> bool:
        limpio = f" {sin_acentos(re.sub(r'[^\w\s]', ' ', texto))} "
        return any(f" {a} " in limpio for a in self.alias)


def _opciones(valores, campo: str) -> tuple[Opcion, ...]:
    if not isinstance(valores, list) or not valores:
        raise ErrorNegocio(f"negocio.json: '{campo}' tiene que ser una lista no vacía")
    opciones = []
    for v in valores:
        partes = [p.strip() for p in str(v).split("|") if p.strip()]
        if not partes:
            raise ErrorNegocio(f"negocio.json: hay un elemento vacío en '{campo}'")
        opciones.append(Opcion(partes[0], tuple(sin_acentos(re.sub(r"[^\w\s]", " ", p)) for p in partes)))
    return tuple(opciones)


@dataclass(frozen=True)
class Negocio:
    nombre: str
    rubro: str
    descripcion: str
    servicios: tuple[Opcion, ...]
    zonas: tuple[Opcion, ...]
    moneda: str = "ARS"
    presupuesto_minimo: int = 0
    presupuesto_alto: int = 0
    umbral_caliente: int = 7
    umbral_tibio: int = 4
    tono: str = ""
    mensajes: dict = field(default_factory=dict)

    def servicio_de(self, texto: str | None) -> str | None:
        return next((s.nombre for s in self.servicios if texto and s.coincide(texto)), None)

    def zona_de(self, texto: str | None) -> str | None:
        return next((z.nombre for z in self.zonas if texto and z.coincide(texto)), None)

    def mensaje(self, clave: str) -> str:
        return self.mensajes.get(clave, "")


def cargar(ruta: Path) -> Negocio:
    try:
        datos = json.loads(Path(ruta).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ErrorNegocio(f"No existe {ruta} (copiá negocio.json del plano y adaptalo)") from None
    except json.JSONDecodeError as e:
        raise ErrorNegocio(f"{ruta} no es JSON válido: {e}") from None
    if not isinstance(datos, dict) or not str(datos.get("nombre") or "").strip():
        raise ErrorNegocio('negocio.json: falta \'nombre\'. Arreglo: poné "nombre": "<nombre comercial del cliente>"')
    enteros = {}
    for campo, defecto in (("presupuesto_minimo", 0), ("presupuesto_alto", 0), ("umbral_caliente", 7), ("umbral_tibio", 4)):
        valor = datos.get(campo, defecto)
        if isinstance(valor, bool) or not isinstance(valor, (int, float, str)):
            valor = None
        try:
            enteros[campo] = int(valor)
        except (TypeError, ValueError):
            digitos = re.sub(r"\D", "", str(valor)) if valor is not None else ""
            sugerido = int(digitos) if digitos else defecto
            raise ErrorNegocio(f"negocio.json: presupuestos y umbrales tienen que ser números enteros sin puntos ni "
                               f"comillas ('{campo}' vale {valor!r}). Arreglo: poné \"{campo}\": {sugerido}") from None
    minimo, alto = enteros["presupuesto_minimo"], enteros["presupuesto_alto"]
    caliente, tibio = enteros["umbral_caliente"], enteros["umbral_tibio"]
    if minimo < 0:
        raise ErrorNegocio(f"negocio.json: presupuesto_minimo no puede ser negativo (vale {minimo}). "
                           "Arreglo: poné \"presupuesto_minimo\": 0")
    if alto and alto < minimo:
        raise ErrorNegocio(f"negocio.json: presupuesto_alto ({alto}) tiene que ser mayor o igual que presupuesto_minimo "
                           f"({minimo}). Arreglo: poné \"presupuesto_alto\": {minimo * 4} y no toques presupuesto_minimo")
    if not 0 < tibio < caliente <= 10:
        raise ErrorNegocio(f"negocio.json: tiene que cumplirse 0 < umbral_tibio < umbral_caliente <= 10 (el puntaje "
                           f"va de 0 a 10; valen {tibio} y {caliente}). Arreglo: poné \"umbral_tibio\": 4 y "
                           "\"umbral_caliente\": 7")
    moneda = str(datos.get("moneda", "ARS")).strip()
    if not re.fullmatch(r"[A-Za-z]{3}", moneda):
        sugerida = {"$": "ARS", "PESOS": "ARS", "US$": "USD", "U$S": "USD", "DOLARES": "USD", "DÓLARES": "USD",
                    "€": "EUR"}.get(moneda.upper(), "ARS")
        raise ErrorNegocio(f"negocio.json: 'moneda' es el código de 3 letras (vale {moneda!r}). "
                           f"Arreglo: poné \"moneda\": \"{sugerida}\"")
    for clave, texto in MENSAJES_POR_DEFECTO.items():
        if not str(datos.get(clave) or "").strip():
            raise ErrorNegocio(f"negocio.json: falta '{clave}' (sin él el bot mandaría un mensaje vacío). "
                               f"Arreglo: poné \"{clave}\": \"{texto}\"")
    servicios, zonas = _opciones(datos.get("servicios"), "servicios"), _opciones(datos.get("zonas"), "zonas")
    for campo, opciones in (("servicios", servicios), ("zonas", zonas)):
        _sin_sinonimos_repetidos(campo, opciones)
    return Negocio(
        nombre=str(datos["nombre"]).strip(), rubro=str(datos.get("rubro", "")), descripcion=str(datos.get("descripcion", "")),
        servicios=servicios, zonas=zonas,
        moneda=moneda.upper(), presupuesto_minimo=minimo, presupuesto_alto=alto,
        umbral_caliente=caliente, umbral_tibio=tibio, tono=str(datos.get("tono", "")),
        mensajes={k: str(v) for k, v in datos.items() if k.startswith("mensaje_")},
    )


MENSAJES_POR_DEFECTO = {
    "mensaje_cierre": "Gracias. Ya tengo todo lo que necesito; un asesor te escribe a la brevedad.",
    "mensaje_cierre_frio": "Gracias por los datos. Te escribimos cuando tengamos disponibilidad.",
    "mensaje_derivar": "Perfecto, te paso con una persona del equipo que te responde por acá.",
    "mensaje_baja": "Listo, no te vamos a escribir más. Si más adelante lo necesitás, escribinos por acá.",
}


def _sin_sinonimos_repetidos(campo: str, opciones: tuple[Opcion, ...]) -> None:
    """El mismo sinónimo en dos opciones: siempre gana la primera y la otra nunca se elige."""
    visto: dict[str, str] = {}
    for opcion in opciones:
        for alias in opcion.alias:
            if alias in visto and visto[alias] != opcion.nombre:
                raise ErrorNegocio(f"negocio.json: en '{campo}' el sinónimo '{alias}' está en '{visto[alias]}' y en "
                                   f"'{opcion.nombre}' (siempre ganaría '{visto[alias]}'). Arreglo: sacá '{alias}' "
                                   f"de la línea de '{opcion.nombre}'")
            visto[alias] = opcion.nombre


# ---------------------------------------------------------------------- puntaje
@dataclass(frozen=True)
class Calificacion:
    puntaje: int            # 0 a 10
    temperatura: str        # caliente, tibio, frio
    motivo: str             # explicación corta para el vendedor y el CRM


def calificar(negocio: Negocio, datos: dict) -> Calificacion:
    """Puntaje 0-10: necesidad (3) + presupuesto (3) + urgencia (2) + zona (2).

    `datos` usa las claves de ia.DatosLead: necesidad, presupuesto_monto, presupuesto_moneda, presupuesto_texto,
    urgencia (alta/media/baja), zona.
    """
    puntos, motivos = 0, []
    necesidad = (datos.get("necesidad") or "").strip()
    servicio = negocio.servicio_de(necesidad)
    if servicio:
        puntos += 3
        motivos.append(f"necesita {servicio}")
    elif necesidad:
        puntos += 1
        motivos.append(f"necesidad fuera de lo habitual ({necesidad[:60]})")
    else:
        motivos.append("no dijo qué necesita")

    monto, moneda = datos.get("presupuesto_monto"), (datos.get("presupuesto_moneda") or negocio.moneda).upper()
    if isinstance(monto, int) and monto > 0 and moneda == negocio.moneda.upper():
        if negocio.presupuesto_alto and monto >= negocio.presupuesto_alto:
            puntos += 3
            motivos.append(f"presupuesto alto ({_monto(monto, moneda)})")
        elif monto >= negocio.presupuesto_minimo:
            puntos += 2
            motivos.append(f"presupuesto razonable ({_monto(monto, moneda)})")
        else:
            motivos.append(f"presupuesto bajo ({_monto(monto, moneda)}, mínimo {_monto(negocio.presupuesto_minimo, moneda)})")
    elif isinstance(monto, int) and monto > 0:
        puntos += 1
        motivos.append(f"presupuesto en {moneda} ({monto}): revisarlo a mano")
    elif (datos.get("presupuesto_texto") or "").strip():
        puntos += 1
        motivos.append("no tiene un presupuesto definido")
    else:
        motivos.append("sin dato de presupuesto")

    urgencia = datos.get("urgencia")
    puntos += {"alta": 2, "media": 1}.get(urgencia, 0)
    motivos.append({"alta": "lo necesita ya", "media": "lo necesita en las próximas semanas",
                    "baja": "sin apuro"}.get(urgencia, "sin dato de urgencia"))

    zona_texto = (datos.get("zona") or "").strip()
    zona = negocio.zona_de(zona_texto)
    fuera_de_zona = bool(zona_texto) and not zona
    if zona:
        puntos += 2
        motivos.append(f"zona {zona}")
    elif fuera_de_zona:
        motivos.append(f"fuera de zona ({zona_texto[:40]})")
    else:
        motivos.append("sin dato de zona")

    puntos = max(0, min(10, puntos))
    if fuera_de_zona:  # no se lo puede atender: nunca es caliente
        temperatura = "frio"
    elif puntos >= negocio.umbral_caliente:
        temperatura = "caliente"
    elif puntos >= negocio.umbral_tibio:
        temperatura = "tibio"
    else:
        temperatura = "frio"
    return Calificacion(puntos, temperatura, "; ".join(motivos))


def _monto(valor: int, moneda: str) -> str:
    return f"{'$' if moneda == 'ARS' else moneda} {valor:,}".replace(",", ".")
