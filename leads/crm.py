"""Adaptadores de CRM: HubSpot, Pipedrive, Google Sheets y uno falso (pruebas y demo).

Todos cumplen `guardar(lead) -> crm_id`: crean o actualizan el contacto SIN duplicar y devuelven el id a guardar
en la base para las próximas actualizaciones. Los errores salen como ErrorCRM (reintentable o no); la cola de
sincronización (sincronizar.py) reintenta con espera creciente.
"""

import json
import logging
import random
import re
import time
from typing import Callable, Protocol

import httpx

log = logging.getLogger("leads.crm")

REINTENTABLES = {408, 429, 500, 502, 503, 504}


class ErrorCRM(Exception):
    def __init__(self, mensaje: str, reintentable: bool = True, status: int | None = None):
        super().__init__(mensaje)
        self.reintentable, self.status = reintentable, status
        self.crm_id_parcial: str | None = None  # lo que se llegó a crear antes del error (se guarda igual)


class CRM(Protocol):
    nombre: str

    def guardar(self, lead: dict) -> str: ...


def _datos(lead: dict) -> dict:
    datos = lead.get("datos") or {}
    return json.loads(datos) if isinstance(datos, str) else datos


def _presupuesto(datos: dict) -> str:
    if datos.get("presupuesto_monto"):
        return f"{datos.get('presupuesto_moneda') or 'ARS'} {datos['presupuesto_monto']}"
    return datos.get("presupuesto_texto") or ""


class _HTTP:
    """Un solo cliente HTTP con timeout y reintentos para 429/5xx/red (respetando Retry-After)."""

    def __init__(self, servicio: str, http: httpx.Client | None, encabezados: dict, intentos: int = 3, dormir=time.sleep):
        self.servicio, self.encabezados, self.intentos, self.dormir = servicio, encabezados, intentos, dormir
        self.http = http or httpx.Client(timeout=httpx.Timeout(20, connect=5))

    def pedir(self, metodo: str, url: str, **kw) -> httpx.Response:
        for intento in range(self.intentos):
            ultimo = intento == self.intentos - 1
            try:
                r = self.http.request(metodo, url, headers=self.encabezados, **kw)
            except (httpx.TimeoutException, httpx.NetworkError) as e:
                if ultimo:
                    raise ErrorCRM(f"{self.servicio}: sin conexión ({e})") from e
                self.dormir(random.uniform(0, min(8.0, 0.5 * 2 ** intento)))
                continue
            if r.status_code in REINTENTABLES and not ultimo:
                espera = r.headers.get("Retry-After", "")
                self.dormir(min(float(espera), 30.0) if espera.isdigit() else random.uniform(0, min(8.0, 0.5 * 2 ** intento)))
                continue
            if r.status_code >= 400 and r.status_code != 404:
                raise ErrorCRM(f"{self.servicio} respondió {r.status_code}: {r.text[:300]}",
                               reintentable=r.status_code in REINTENTABLES, status=r.status_code)
            return r
        raise ErrorCRM(f"{self.servicio}: sin respuesta")  # no debería llegar acá


def _json(r: httpx.Response, servicio: str) -> dict:
    try:
        return r.json()
    except ValueError:
        raise ErrorCRM(f"{servicio}: respuesta que no es JSON ({r.status_code})") from None


# ---------------------------------------------------------------------- HubSpot
ESTADO_HUBSPOT = {"nuevo": "NEW", "contactado": "ATTEMPTED_TO_CONTACT", "calificando": "CONNECTED",
                  "calificado": "IN_PROGRESS", "derivado": "IN_PROGRESS", "sin_respuesta": "ATTEMPTED_TO_CONTACT",
                  "baja": "UNQUALIFIED", "sin_whatsapp": "NEW", "error_envio": "NEW"}


class HubSpot:
    nombre = "hubspot"

    def __init__(self, token: str, url: str = "https://api.hubapi.com", propiedades_extra: bool = False,
                 http: httpx.Client | None = None, dormir=time.sleep):
        if not token:
            raise ErrorCRM("Falta HUBSPOT_TOKEN", reintentable=False)
        self.url, self.extra = url.rstrip("/"), propiedades_extra
        self.h = _HTTP("HubSpot", http, {"Authorization": f"Bearer {token}"}, dormir=dormir)

    def propiedades(self, lead: dict) -> dict:
        props = {"hs_lead_status": ESTADO_HUBSPOT.get(lead["estado"], "NEW")}
        nombre = (lead.get("nombre") or "").split(" ", 1)
        if nombre[0]:  # vacío no se manda: un PATCH con "" borraría el nombre que ya tenía en HubSpot
            props["firstname"] = nombre[0]
        if len(nombre) > 1 and nombre[1]:
            props["lastname"] = nombre[1]
        if lead.get("email"):
            props["email"] = lead["email"]
        if lead.get("telefono"):
            props["phone"] = "+" + lead["telefono"]
        if self.extra:  # propiedades propias: crearlas antes en HubSpot (si no, responde 400)
            props.update(lead_puntaje=lead.get("puntaje"), lead_temperatura=lead.get("temperatura") or "",
                         lead_motivo=(lead.get("motivo") or "")[:1000], lead_fuente=lead.get("fuente") or "")
        return {k: ("" if v is None else v) for k, v in props.items()}

    def guardar(self, lead: dict) -> str:
        props = self.propiedades(lead)
        base = f"{self.url}/crm/v3/objects/contacts"
        if lead.get("crm_id"):
            r = self.h.pedir("PATCH", f"{base}/{lead['crm_id']}", json={"properties": props})
            if r.status_code != 404:
                return str(lead["crm_id"])
            log.warning("HubSpot: el contacto %s ya no existe, lo vuelvo a crear", lead["crm_id"])
        if lead.get("email"):
            r = self.h.pedir("POST", f"{base}/batch/upsert",
                             json={"inputs": [{"idProperty": "email", "id": lead["email"], "properties": props}]})
            resultados = _json(r, "HubSpot").get("results") or []
            if not resultados or not resultados[0].get("id"):
                raise ErrorCRM("HubSpot: el upsert no devolvió el id del contacto")
            return str(resultados[0]["id"])
        # Sin email: buscar por teléfono (la búsqueda tarda unos segundos en ver contactos nuevos).
        r = self.h.pedir("POST", f"{base}/search", json={
            "filterGroups": [{"filters": [{"propertyName": "phone", "operator": "EQ", "value": props["phone"]}]}],
            "properties": ["phone"], "limit": 1})
        encontrados = _json(r, "HubSpot").get("results") or []
        if encontrados:
            contacto_id = str(encontrados[0]["id"])
            self.h.pedir("PATCH", f"{base}/{contacto_id}", json={"properties": props})
            return contacto_id
        r = self.h.pedir("POST", base, json={"properties": props})
        return str(_json(r, "HubSpot")["id"])


# ---------------------------------------------------------------------- Pipedrive
class Pipedrive:
    """Persona en API v2 + lead en API v1 (el lead solo existe en v1). crm_id = 'persona:lead:nota'."""

    nombre = "pipedrive"

    def __init__(self, token: str, url: str = "https://api.pipedrive.com", http: httpx.Client | None = None,
                 dormir=time.sleep):
        if not token:
            raise ErrorCRM("Falta PIPEDRIVE_TOKEN", reintentable=False)
        self.url = url.rstrip("/")
        self.h = _HTTP("Pipedrive", http, {"x-api-token": token}, dormir=dormir)

    def _buscar_persona(self, term: str, campo: str) -> int | None:
        r = self.h.pedir("GET", f"{self.url}/api/v2/persons/search",
                         params={"term": term, "fields": campo, "exact_match": "true", "limit": 1})
        items = ((_json(r, "Pipedrive").get("data") or {}).get("items")) or []
        return int(items[0]["item"]["id"]) if items else None

    def guardar(self, lead: dict) -> str:
        # Son hasta 3 pedidos (persona, lead, nota): si uno falla, lo ya creado viaja en el error para que el
        # reintento no cree otro lead u otra persona en Pipedrive.
        ids = (str(lead.get("crm_id") or "").split(":") + ["", "", ""])[:3]
        try:
            return self._guardar(lead, ids)
        except ErrorCRM as e:
            if any(ids):
                e.crm_id_parcial = ":".join(ids)
            raise

    def _guardar(self, lead: dict, ids: list[str]) -> str:
        persona, lead_pd, nota = ids
        cuerpo = {"name": lead.get("nombre") or lead.get("telefono") or lead.get("email")}
        if lead.get("email"):
            cuerpo["emails"] = [{"value": lead["email"], "primary": True, "label": "work"}]
        if lead.get("telefono"):
            cuerpo["phones"] = [{"value": "+" + lead["telefono"], "primary": True, "label": "mobile"}]
        if not persona:
            encontrada = (self._buscar_persona("+" + lead["telefono"], "phone") if lead.get("telefono") else None) or \
                         (self._buscar_persona(lead["email"], "email") if lead.get("email") else None)
            if encontrada:
                persona = str(encontrada)
            else:
                r = self.h.pedir("POST", f"{self.url}/api/v2/persons", json=cuerpo)
                persona = str((_json(r, "Pipedrive").get("data") or {})["id"])
            ids[0] = persona
        datos = _datos(lead)
        titulo = f"{lead.get('nombre') or 'Lead'} - {datos.get('necesidad') or lead.get('fuente')}"[:200]
        if lead.get("temperatura"):
            titulo = f"[{lead['temperatura']} {lead.get('puntaje')}/10] {titulo}"[:200]
        if lead_pd:
            r = self.h.pedir("PATCH", f"{self.url}/api/v1/leads/{lead_pd}", json={"title": titulo})
            if r.status_code == 404:
                lead_pd = ids[1] = ""
        if not lead_pd:
            r = self.h.pedir("POST", f"{self.url}/api/v1/leads", json={"title": titulo, "person_id": int(persona)})
            lead_pd = ids[1] = str((_json(r, "Pipedrive").get("data") or {})["id"])
        if lead.get("motivo") and not nota:  # una sola nota, cuando ya hay calificación
            contenido = (f"Calificación automática: {lead.get('temperatura')} ({lead.get('puntaje')}/10). "
                         f"Motivo: {lead['motivo']}. Presupuesto: {_presupuesto(datos) or '-'}.")
            self.h.pedir("POST", f"{self.url}/api/v1/notes", json={"content": contenido, "lead_id": lead_pd})
            nota = "1"
        return f"{persona}:{lead_pd}:{nota}"


# ---------------------------------------------------------------------- Google Sheets
COLUMNAS_SHEETS = ["id", "creado", "nombre", "telefono", "email", "fuente", "estado", "temperatura", "puntaje",
                   "motivo", "necesidad", "zona", "urgencia", "presupuesto", "actualizado"]


def _celda(valor) -> str | int:
    if isinstance(valor, int):
        return valor
    texto = "" if valor is None else str(valor)
    # RAW ya evita fórmulas en Sheets; el apóstrofo además protege si alguien exporta a CSV y abre en Excel.
    # No se toca lo que es solo un número o un teléfono ("+5491158973378"): con RAW el apóstrofo quedaría visible.
    if texto[:1] in ("=", "@") or (texto[:1] in ("+", "-") and not re.fullmatch(r"[+-][\d\s().-]*", texto)):
        return "'" + texto
    return texto


def fila_sheets(lead: dict) -> list:
    datos = _datos(lead)
    valores = {**lead, "telefono": ("+" + lead["telefono"]) if lead.get("telefono") else "",
               "necesidad": datos.get("necesidad"), "zona": datos.get("zona"), "urgencia": datos.get("urgencia"),
               "presupuesto": _presupuesto(datos)}
    return [_celda(valores.get(c)) for c in COLUMNAS_SHEETS]


def token_cuenta_de_servicio(ruta_json) -> Callable[[], str]:
    """Token de Google con la librería oficial google-auth (se renueva solo al vencer)."""
    from google.auth.transport.requests import Request  # noqa: PLC0415 - solo si se usa Sheets
    from google.oauth2 import service_account  # noqa: PLC0415

    credenciales = service_account.Credentials.from_service_account_file(
        str(ruta_json), scopes=["https://www.googleapis.com/auth/spreadsheets"])

    def obtener() -> str:
        if not credenciales.valid:
            credenciales.refresh(Request())
        return credenciales.token

    return obtener


class Sheets:
    nombre = "sheets"

    def __init__(self, planilla_id: str, hoja: str, obtener_token: Callable[[], str],
                 url: str = "https://sheets.googleapis.com", http: httpx.Client | None = None, dormir=time.sleep):
        if not planilla_id:
            raise ErrorCRM("Falta SHEETS_ID", reintentable=False)
        self.base = f"{url.rstrip('/')}/v4/spreadsheets/{planilla_id}/values"
        self.hoja, self.obtener_token = hoja.replace("'", "''"), obtener_token
        self.h = _HTTP("Google Sheets", http, {}, dormir=dormir)

    def _rango(self, celdas: str) -> str:
        return f"'{self.hoja}'!{celdas}"

    def guardar(self, lead: dict) -> str:
        self.h.encabezados = {"Authorization": f"Bearer {self.obtener_token()}"}
        r = self.h.pedir("GET", f"{self.base}/{self._rango('A:A')}")
        if r.status_code == 404:
            raise ErrorCRM("Google Sheets: no existe la planilla o la hoja (revisar SHEETS_ID y SHEETS_HOJA)",
                           reintentable=False, status=404)
        columna = _json(r, "Google Sheets").get("values") or []
        ultima = chr(ord("A") + len(COLUMNAS_SHEETS) - 1)
        fila = fila_sheets(lead)
        if not columna:  # planilla vacía: primero los encabezados
            self.h.pedir("POST", f"{self.base}/{self._rango('A1')}:append",
                         params={"valueInputOption": "RAW", "insertDataOption": "INSERT_ROWS"},
                         json={"values": [COLUMNAS_SHEETS]})
        numero = next((i + 1 for i, celdas in enumerate(columna) if celdas and str(celdas[0]) == str(lead["id"])), None)
        if numero:
            self.h.pedir("PUT", f"{self.base}/{self._rango(f'A{numero}:{ultima}{numero}')}",
                         params={"valueInputOption": "RAW"}, json={"values": [fila]})
        else:
            self.h.pedir("POST", f"{self.base}/{self._rango(f'A:{ultima}')}:append",
                         params={"valueInputOption": "RAW", "insertDataOption": "INSERT_ROWS"}, json={"values": [fila]})
        return f"fila-id-{lead['id']}"


# ---------------------------------------------------------------------- falso
class CRMFalso:
    """Guarda en memoria lo que se habría mandado. `fallar` simula un CRM caído."""

    nombre = "falso"

    def __init__(self):
        self.contactos: dict[str, dict] = {}
        self.llamadas = 0
        self.fallar: ErrorCRM | None = None

    def guardar(self, lead: dict) -> str:
        self.llamadas += 1
        if self.fallar:
            raise self.fallar
        crm_id = lead.get("crm_id") or f"falso-{len(self.contactos) + 1}"
        self.contactos[crm_id] = {k: lead.get(k) for k in ("id", "nombre", "telefono", "email", "estado", "puntaje",
                                                             "temperatura", "motivo")}
        return crm_id


def crear_crm(config, http: httpx.Client | None = None) -> CRM | None:
    if config.crm == "hubspot":
        return HubSpot(config.hubspot_token, config.hubspot_url, config.hubspot_propiedades_extra, http)
    if config.crm == "pipedrive":
        return Pipedrive(config.pipedrive_token, config.pipedrive_url, http)
    if config.crm == "sheets":
        if not config.google_credenciales:
            raise ErrorCRM("Falta GOOGLE_CREDENCIALES (ruta al JSON de la cuenta de servicio)", reintentable=False)
        return Sheets(config.sheets_id, config.sheets_hoja, token_cuenta_de_servicio(config.google_credenciales), http=http)
    return None
