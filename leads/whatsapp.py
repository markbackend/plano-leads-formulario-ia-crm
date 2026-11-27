"""WhatsApp Cloud API (Meta): leer mensajes del webhook y enviar textos y plantillas.

Copiado y recortado de plano-turnos-whatsapp (probado allí). `ClienteWhatsApp` habla con Meta; `ClienteFalso`
tiene la misma interfaz y guarda lo que habría enviado (demo, pruebas y uso sin cuenta de Meta).
"""

import logging
import random
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

import httpx

log = logging.getLogger("leads.whatsapp")

MAX_TEXTO = 4096
REINTENTABLES = {429, 500, 502, 503, 504}


@dataclass(frozen=True)
class Entrante:
    id: str
    telefono: str
    texto: str
    tipo: str = "text"
    nombre: str | None = None
    fecha: datetime | None = None


def leer_mensajes(aviso: dict) -> list[Entrante]:
    """Saca los mensajes de un aviso del webhook. Ignora los estados (sent, delivered, read) y lo que no entiende."""
    mensajes: list[Entrante] = []
    if not isinstance(aviso, dict):
        return mensajes
    for entrada in aviso.get("entry") or []:
        for cambio in (entrada or {}).get("changes") or []:
            if not isinstance(cambio, dict) or cambio.get("field", "messages") != "messages":
                continue
            valor = cambio.get("value") or {}
            nombres = {c.get("wa_id"): (c.get("profile") or {}).get("name")
                       for c in valor.get("contacts") or [] if isinstance(c, dict)}
            for m in valor.get("messages") or []:
                if not isinstance(m, dict) or not m.get("id") or not m.get("from"):
                    continue
                tipo = str(m.get("type") or "desconocido")
                texto = ""
                if tipo == "text":
                    texto = str((m.get("text") or {}).get("body") or "")
                elif tipo == "interactive":
                    inter = m.get("interactive") or {}
                    texto = str((inter.get("button_reply") or inter.get("list_reply") or {}).get("title") or "")
                elif tipo == "button":  # botón de respuesta rápida de una plantilla
                    texto = str((m.get("button") or {}).get("text") or "")
                try:
                    fecha = datetime.fromtimestamp(int(m.get("timestamp") or 0), tz=timezone.utc)
                except (TypeError, ValueError, OverflowError):
                    fecha = None
                mensajes.append(Entrante(id=str(m["id"]), telefono=str(m["from"]), texto=texto[:MAX_TEXTO], tipo=tipo,
                                         nombre=nombres.get(m["from"]), fecha=fecha))
    return mensajes


@dataclass(frozen=True)
class Estado:
    wamid: str
    estado: str                 # sent, delivered, read, failed
    telefono: str
    codigo_error: int | None = None


def leer_estados(aviso: dict) -> list[Estado]:
    """Estados de los mensajes enviados. Un 'failed' puede llegar acá aunque el envío haya respondido 200."""
    estados: list[Estado] = []
    if not isinstance(aviso, dict):
        return estados
    for entrada in aviso.get("entry") or []:
        for cambio in (entrada or {}).get("changes") or []:
            if not isinstance(cambio, dict) or cambio.get("field", "messages") != "messages":
                continue
            for e in (cambio.get("value") or {}).get("statuses") or []:
                if not isinstance(e, dict) or not e.get("id"):
                    continue
                error = (e.get("errors") or [{}])[0] or {}
                try:
                    codigo = int(error["code"]) if error.get("code") is not None else None
                except (TypeError, ValueError):
                    codigo = None
                estados.append(Estado(str(e["id"]), str(e.get("status") or ""), str(e.get("recipient_id") or ""), codigo))
    return estados


@dataclass(frozen=True)
class Texto:
    para: str
    texto: str


@dataclass(frozen=True)
class Plantilla:
    para: str
    nombre: str
    idioma: str
    parametros: tuple[str, ...] = field(default_factory=tuple)


Salida = Texto | Plantilla


def cuerpo_de(salida: Salida) -> dict:
    """Arma el JSON exacto que pide la Cloud API."""
    base = {"messaging_product": "whatsapp", "recipient_type": "individual", "to": salida.para}
    if isinstance(salida, Texto):
        texto = salida.texto if len(salida.texto) <= MAX_TEXTO else salida.texto[: MAX_TEXTO - 1] + "…"
        return {**base, "type": "text", "text": {"preview_url": False, "body": texto}}
    if isinstance(salida, Plantilla):
        plantilla: dict = {"name": salida.nombre, "language": {"code": salida.idioma}}
        if salida.parametros:
            # Meta rechaza parámetros vacíos o con saltos de línea / tabs / más de 4 espacios seguidos.
            plantilla["components"] = [{"type": "body", "parameters": [
                {"type": "text", "text": (" ".join(str(p).split()) or "-")[:1000]} for p in salida.parametros]}]
        return {**base, "type": "template", "template": plantilla}
    raise TypeError(f"Tipo de salida desconocido: {type(salida).__name__}")


def resumen(salida: Salida) -> str:
    if isinstance(salida, Texto):
        return salida.texto
    return f"[plantilla {salida.nombre}] " + " | ".join(salida.parametros)


class ErrorWhatsApp(Exception):
    def __init__(self, mensaje: str, status: int | None = None, codigo: int | None = None):
        super().__init__(mensaje)
        self.status, self.codigo = status, codigo

    @property
    def fuera_de_ventana(self) -> bool:
        # 131047: pasaron más de 24 h desde el último mensaje del cliente (se compara el número, no el texto).
        return self.codigo == 131047


class ClienteWhatsApp:
    """Envía por la Cloud API con timeout, un solo cliente HTTP reutilizado y reintentos con backoff + jitter."""

    def __init__(self, token: str, phone_number_id: str, api_version: str = "v27.0",
                 graph_url: str = "https://graph.facebook.com", http: httpx.Client | None = None,
                 intentos: int = 3, dormir=time.sleep):
        self.url = f"{graph_url.rstrip('/')}/{api_version}/{phone_number_id}/messages"
        self.http = http or httpx.Client(timeout=httpx.Timeout(15, connect=5))
        self.encabezados = {"Authorization": f"Bearer {token}"}
        self.intentos, self.dormir = intentos, dormir

    def enviar(self, salida: Salida) -> str | None:
        cuerpo = cuerpo_de(salida)
        for intento in range(self.intentos):
            ultimo = intento == self.intentos - 1
            try:
                r = self.http.post(self.url, json=cuerpo, headers=self.encabezados)
            except (httpx.TimeoutException, httpx.NetworkError) as e:
                log.warning("Error de red enviando a %s (intento %d): %s", salida.para, intento + 1, e)
                if ultimo:
                    raise ErrorWhatsApp(f"Sin conexión con WhatsApp: {e}") from e
                self.dormir(random.uniform(0, min(8.0, 0.5 * 2 ** intento)))
                continue
            if r.status_code < 400:
                try:
                    return ((r.json().get("messages") or [{}])[0]).get("id")
                except ValueError:
                    return None
            codigo, detalle = None, r.text[:300]
            try:
                error = r.json().get("error") or {}
                codigo, detalle = error.get("code"), error.get("message") or detalle
            except ValueError:
                pass
            log.warning("WhatsApp respondió %s (código %s) al enviar a %s: %s", r.status_code, codigo, salida.para, detalle)
            if r.status_code not in REINTENTABLES or ultimo:
                raise ErrorWhatsApp(f"WhatsApp rechazó el mensaje ({r.status_code}): {detalle}", r.status_code, codigo)
            espera = r.headers.get("Retry-After", "")
            self.dormir(min(float(espera), 30.0) if espera.isdigit() else random.uniform(0, min(8.0, 0.5 * 2 ** intento)))
        return None


class ClienteFalso:
    """Misma interfaz que ClienteWhatsApp: no envía nada, guarda las salidas. `fallar` simula errores de Meta."""

    def __init__(self):
        self.enviados: list[tuple[str, Salida]] = []
        self.fallar: ErrorWhatsApp | None = None

    def enviar(self, salida: Salida) -> str:
        cuerpo_de(salida)
        if self.fallar:
            raise self.fallar
        wamid = f"wamid.falso.{len(self.enviados) + 1}"
        self.enviados.append((wamid, salida))
        log.info("[sin enviar] a %s: %s", salida.para, resumen(salida).replace("\n", " / ")[:200])
        return wamid

    def para(self, telefono: str) -> list[Salida]:
        return [s for _, s in self.enviados if s.para == telefono]
