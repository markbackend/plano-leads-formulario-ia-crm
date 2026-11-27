"""Lectura de cada fuente de leads a un formato común (LeadEntrante).

- Formulario propio (JSON firmado o la página /formulario de este sistema)
- Typeform (webhook form_response): por field.ref y por tipo de respuesta
- Meta Lead Ads (webhook 'leadgen' + lectura del lead por Graph API)
"""

import hashlib
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Protocol

import httpx
from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import normalizar

log = logging.getLogger("leads.fuentes")


@dataclass
class LeadEntrante:
    fuente: str
    id_externo: str
    telefono: str | None = None
    email: str | None = None
    nombre: str = ""
    mensaje: str = ""
    fuente_detalle: str = ""
    consentimiento: bool = False
    campos: dict = field(default_factory=dict)   # necesidad, zona, presupuesto, urgencia (texto crudo)
    problemas: list[str] = field(default_factory=list)


# Nombres de campo que se reconocen (en minúsculas, sin acentos). Cada cliente arma sus formularios distinto:
# agregar acá los nombres que use (o en el .env con CAMPOS_EXTRA="ref_del_form=zona,otro=necesidad").
SINONIMOS = {
    "nombre": "nombre", "name": "nombre", "full_name": "nombre", "nombre_completo": "nombre", "nombre_y_apellido": "nombre",
    "first_name": "nombre_pila", "last_name": "apellido", "apellido": "apellido",
    "telefono": "telefono", "phone": "telefono", "phone_number": "telefono", "celular": "telefono", "whatsapp": "telefono",
    "email": "email", "mail": "email", "correo": "email",
    "mensaje": "mensaje", "message": "mensaje", "consulta": "mensaje", "comentarios": "mensaje",
    "servicio": "necesidad", "necesidad": "necesidad", "que_necesitas": "necesidad", "producto": "necesidad",
    "zona": "zona", "barrio": "zona", "localidad": "zona", "ciudad": "zona", "city": "zona",
    "presupuesto": "presupuesto", "budget": "presupuesto",
    "urgencia": "urgencia", "cuando": "urgencia", "plazo": "urgencia",
    "consentimiento": "consentimiento", "acepto": "consentimiento",
}


def _clave(nombre: str, extra: dict) -> str | None:
    limpio = normalizar.sin_acentos(str(nombre)).replace(" ", "_").replace("?", "").replace("¿", "")
    return extra.get(limpio) or SINONIMOS.get(limpio)


def _armar(fuente: str, id_externo: str, valores: dict, detalle: str = "", pais: str = "54") -> LeadEntrante:
    """valores: {clave_común: valor}. Normaliza teléfono y email; los errores quedan en `problemas`."""
    lead = LeadEntrante(fuente=fuente, id_externo=str(id_externo)[:200], fuente_detalle=detalle[:200])
    try:
        lead.telefono = normalizar.telefono_ar(valores.get("telefono"), pais)
    except normalizar.DatoInvalido as e:
        lead.problemas.append(str(e))
    try:
        lead.email = normalizar.email(valores.get("email"))
    except normalizar.DatoInvalido as e:
        lead.problemas.append(str(e))
    nombre = valores.get("nombre") or " ".join(x for x in (valores.get("nombre_pila"), valores.get("apellido")) if x)
    lead.nombre = normalizar.nombre(nombre)
    lead.mensaje = normalizar.texto_corto(valores.get("mensaje"), 1000)
    lead.consentimiento = str(valores.get("consentimiento", "")).strip().lower() in ("1", "true", "si", "sí", "on", "yes", "acepto")
    lead.campos = {k: normalizar.texto_corto(str(valores[k]), 200) for k in ("necesidad", "zona", "presupuesto", "urgencia")
                   if valores.get(k) not in (None, "")}
    return lead


# ---------------------------------------------------------------------- formulario propio
class FormularioIn(BaseModel):
    """Webhook JSON del formulario del sitio del cliente (WordPress, Elementor, landing propia, n8n...)."""
    # Muchos plugins mandan el teléfono o el id como número: se aceptan como texto.
    model_config = ConfigDict(extra="ignore", coerce_numbers_to_str=True)
    id: str | None = Field(None, max_length=100, description="Id del envío (para no duplicar si el sitio reintenta)")
    nombre: str = Field("", max_length=120)
    telefono: str | None = Field(None, max_length=40)
    email: str | None = Field(None, max_length=254)
    mensaje: str = Field("", max_length=2000)
    servicio: str | None = Field(None, max_length=200)
    zona: str | None = Field(None, max_length=120)
    presupuesto: str | int | float | None = Field(None)
    urgencia: str | None = Field(None, max_length=120)
    consentimiento: bool = False
    origen: str = Field("", max_length=200, description="Página o campaña (utm_source, etc.)")

    @field_validator("consentimiento", mode="before")
    @classmethod
    def _consentimiento(cls, v):
        """Casillas de WordPress/Elementor/n8n: true, "si", "sí", "on", "acepto", "1"... (vacío o null = no)."""
        if isinstance(v, str):
            return normalizar.sin_acentos(v) in ("1", "true", "si", "on", "yes", "acepto", "aceptado")
        return bool(v)


def desde_formulario(datos: FormularioIn, cuerpo: bytes, pais: str = "54") -> LeadEntrante:
    id_externo = datos.id or hashlib.sha256(cuerpo).hexdigest()[:32]
    valores = datos.model_dump()
    valores["necesidad"] = valores.pop("servicio")
    return _armar("formulario", id_externo, valores, datos.origen, pais)


# ---------------------------------------------------------------------- Typeform
def _valor_typeform(respuesta: dict):
    tipo = respuesta.get("type")
    valor = respuesta.get(tipo)
    if tipo == "choice":
        valor = (valor or {}).get("label") or (valor or {}).get("other")
    elif tipo == "choices":
        valor = ", ".join((valor or {}).get("labels") or [])
    elif tipo == "boolean":
        valor = "si" if valor else "no"
    return valor


def desde_typeform(aviso: dict, extra: dict | None = None, pais: str = "54") -> LeadEntrante | None:
    """None si el aviso no es una respuesta de formulario."""
    extra = extra or {}
    if not isinstance(aviso, dict) or aviso.get("event_type") != "form_response":
        return None
    respuesta = aviso.get("form_response") or {}
    valores: dict = {}
    for r in respuesta.get("answers") or []:
        if not isinstance(r, dict):
            continue
        tipo, ref = r.get("type"), ((r.get("field") or {}).get("ref") or "")
        clave = _clave(ref, extra) if ref else None
        if not clave and tipo == "email":
            clave = "email"
        if not clave and tipo == "phone_number":
            clave = "telefono"
        if clave and clave not in valores:
            valores[clave] = _valor_typeform(r)
    ocultos = respuesta.get("hidden") or {}
    detalle = " ".join(f"{k}={v}" for k, v in ocultos.items() if isinstance(v, (str, int)))[:200]
    for k, v in ocultos.items():  # un campo oculto también puede traer datos (ej. 'zona' según la landing)
        clave = _clave(k, extra)
        if clave and clave not in valores:
            valores[clave] = v
    id_externo = aviso.get("event_id") or respuesta.get("token") or ""
    if not id_externo:
        return None
    lead = _armar("typeform", id_externo, valores, f"form {respuesta.get('form_id', '')} {detalle}".strip(), pais)
    lead.consentimiento = lead.consentimiento or bool(valores.get("consentimiento") in ("si", True))
    return lead


# ---------------------------------------------------------------------- Meta Lead Ads
def avisos_leadgen(aviso: dict) -> list[dict]:
    """De un aviso de Meta (object 'page'), saca los {leadgen_id, form_id, page_id, ad_id}."""
    if not isinstance(aviso, dict) or aviso.get("object") != "page":
        return []
    salida = []
    for entrada in aviso.get("entry") or []:
        for cambio in (entrada or {}).get("changes") or []:
            if isinstance(cambio, dict) and cambio.get("field") == "leadgen":
                valor = cambio.get("value") or {}
                if valor.get("leadgen_id"):
                    salida.append({k: str(valor.get(k) or "") for k in ("leadgen_id", "form_id", "page_id", "ad_id")})
    return salida


def desde_meta(lead_graph: dict, aviso: dict, extra: dict | None = None, pais: str = "54") -> LeadEntrante:
    """lead_graph = respuesta de GET /{leadgen_id}?fields=field_data,..."""
    valores: dict = {}
    for campo in lead_graph.get("field_data") or []:
        if not isinstance(campo, dict):
            continue
        clave = _clave(campo.get("name") or "", extra or {})
        lista = campo.get("values") or []
        if clave and lista and clave not in valores:
            valores[clave] = ", ".join(str(v) for v in lista)
    detalle = f"form {aviso.get('form_id', '')} ad {aviso.get('ad_id', '')}".strip()
    lead = _armar("meta", aviso["leadgen_id"], valores, detalle, pais)
    lead.consentimiento = True  # el formulario de Meta muestra la política de privacidad del anunciante
    return lead


class LectorLeads(Protocol):
    def obtener(self, leadgen_id: str) -> dict: ...


class ErrorMeta(Exception):
    pass


class LectorMeta:
    """GET https://graph.facebook.com/{version}/{leadgen_id} con token de página (permiso leads_retrieval)."""

    def __init__(self, token: str, version: str = "v27.0", url: str = "https://graph.facebook.com",
                 http: httpx.Client | None = None, dormir=time.sleep):
        self.token, self.base, self.dormir = token, f"{url.rstrip('/')}/{version}", dormir
        self.http = http or httpx.Client(timeout=httpx.Timeout(15, connect=5))

    def obtener(self, leadgen_id: str) -> dict:
        if not self.token:
            raise ErrorMeta("Falta META_PAGE_TOKEN para leer el lead")
        if not leadgen_id.isdigit():
            raise ErrorMeta(f"leadgen_id inválido: {leadgen_id!r}")
        for intento in range(2):
            try:
                r = self.http.get(f"{self.base}/{leadgen_id}",
                                  params={"fields": "field_data,created_time,form_id,ad_id"},
                                  headers={"Authorization": f"Bearer {self.token}"})
            except httpx.HTTPError as e:
                if intento == 0:
                    self.dormir(1)
                    continue
                raise ErrorMeta(f"Sin conexión con Graph API: {e}") from e
            if r.status_code in (429, 500, 502, 503) and intento == 0:
                self.dormir(2)
                continue
            if r.status_code >= 400:
                raise ErrorMeta(f"Graph API respondió {r.status_code}: {r.text[:300]}")
            try:
                return r.json()
            except ValueError as e:
                raise ErrorMeta("Graph API devolvió algo que no es JSON") from e
        raise ErrorMeta("Graph API sin respuesta")


class LectorFalso:
    """Devuelve leads cargados a mano (pruebas y demo)."""

    def __init__(self, leads: dict | None = None):
        self.leads = leads or {}
        self.fallar = False

    def obtener(self, leadgen_id: str) -> dict:
        if self.fallar or leadgen_id not in self.leads:
            raise ErrorMeta(f"Lead {leadgen_id} no disponible")
        return self.leads[leadgen_id]


def campos_extra(texto: str) -> dict:
    """'ref_del_form=zona,cual_es_tu_barrio=zona' -> {'ref_del_form': 'zona', ...} (claves sin acentos)."""
    salida = {}
    for par in (texto or "").split(","):
        if "=" in par:
            k, v = par.split("=", 1)
            k = normalizar.sin_acentos(k.strip()).replace(" ", "_")
            if k and v.strip():
                salida[k] = v.strip()
    return salida


def json_seguro(cuerpo: bytes) -> dict:
    try:
        datos = json.loads(cuerpo)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise ValueError("JSON inválido") from None
    if not isinstance(datos, dict):
        raise ValueError("Se esperaba un objeto JSON")
    return datos
