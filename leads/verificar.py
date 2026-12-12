"""Primera conexión real: revisa con el .env del cliente que cada servicio ACTIVADO responda, sin escribir nada.

    .venv/Scripts/python.exe -m leads.verificar            # usa el .env de la carpeta
    .venv/Scripts/python.exe -m leads.verificar --env otro.env

Hace solo pedidos de LECTURA (GET): no manda mensajes, no crea contactos ni filas. Solo revisa lo que el cliente
activó (WhatsApp si hay token, Lead Ads si hay token de página, el CRM elegido, la IA elegida). Por cada cosa dice
OK, AVISO o FALTA, y si falta, el paso exacto para arreglarlo. Sale con código 1 si algo falta.

Rutas y errores según la documentación oficial (revisada el 12-12-2026, ver APRENDIZAJE.md):
- Graph API: GET /{phone_number_id}, GET /{waba_id}/message_templates?name=, GET /me (token de página).
  Error: {"error": {"message", "type", "code", "error_subcode"}}; 190 = token vencido o inválido, 100 = id que
  no existe o sin permiso, 10 y 200-299 = falta un permiso, 4/17/32/613 = límite de pedidos.
- HubSpot: GET /crm/v3/objects/contacts?limit=1 y GET /crm/v3/properties/contacts/{propiedad}.
- Pipedrive: GET /api/v1/users/me y GET /api/v1/leads?limit=1 (encabezado x-api-token).
- Google Sheets: GET /v4/spreadsheets/{id}?fields=sheets.properties.title (403 = no compartida o API apagada).
- Anthropic: GET /v1/models/{modelo}; OpenAI: GET /v1/models/{modelo} (404 = el modelo no existe).
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import httpx

from . import negocio as negocio_mod
from .config import RAIZ, Config
from .crm import ESTADO_HUBSPOT

OK, AVISO, FALTA = "OK", "AVISO", "FALTA"

# Plantilla -> cantidad de parámetros {{n}} que manda el sistema (ver README, tabla de plantillas)
PARAMETROS_PLANTILLAS = {"plantilla_primer_contacto": 2, "plantilla_seguimiento": 2, "plantilla_aviso_vendedor": 4}
PROPIEDADES_EXTRA_HUBSPOT = {"lead_puntaje": "número", "lead_temperatura": "texto de una línea",
                             "lead_motivo": "texto de varias líneas", "lead_fuente": "texto de una línea"}
MODELO_ANTHROPIC_SUGERIDO = "claude-haiku-5-5"


@dataclass
class Resultado:
    servicio: str
    estado: str          # OK, AVISO o FALTA
    detalle: str
    arreglo: str = ""

    def texto(self) -> str:
        linea = f"[{self.estado:<5}] {self.servicio}: {self.detalle}"
        return linea + (f"\n        Arreglo: {self.arreglo}" if self.arreglo else "")


# ---------------------------------------------------------------------- utilidades
def _cuerpo(r: httpx.Response) -> dict:
    try:
        datos = r.json()
    except ValueError:
        return {}
    return datos if isinstance(datos, dict) else {}


def _error_graph(r: httpx.Response) -> tuple[int | None, str]:
    error = _cuerpo(r).get("error") or {}
    if not isinstance(error, dict):
        return None, r.text[:200]
    codigo = error.get("code")
    return (codigo if isinstance(codigo, int) else None), str(error.get("message") or r.text[:200])


def _resultado_graph(servicio: str, r: httpx.Response, variable_token: str, variable_id: str = "",
                     valor_id: str = "", permisos: str = "") -> Resultado:
    """Traduce un error de la Graph API a un paso concreto."""
    codigo, mensaje = _error_graph(r)
    if codigo == 190:
        return Resultado(servicio, FALTA, f"el token está vencido o es inválido ({mensaje})",
                         f"generá un token nuevo y pegalo en {variable_token}= (para WhatsApp: token permanente de un "
                         "usuario del sistema en business.facebook.com > Configuración > Usuarios del sistema)")
    if codigo == 100 and variable_id:
        return Resultado(servicio, FALTA, f"Meta no encuentra {variable_id}={valor_id} con este token ({mensaje})",
                         f"revisá {variable_id}: es el identificador numérico que muestra Meta (no el número de "
                         "teléfono ni el nombre), y que el token sea de la misma cuenta")
    if codigo == 10 or (isinstance(codigo, int) and 200 <= codigo <= 299):
        return Resultado(servicio, FALTA, f"al token le falta un permiso ({mensaje})",
                         f"generá el token de nuevo marcando los permisos {permisos or 'que pide el README'} y "
                         f"pegalo en {variable_token}=")
    if codigo in (4, 17, 32, 613, 80007):
        return Resultado(servicio, AVISO, f"Meta frenó los pedidos por límite ({mensaje})",
                         "esperá unos minutos y volvé a correr la verificación")
    return Resultado(servicio, FALTA, f"Meta respondió {r.status_code}: {mensaje}",
                     "revisá el mensaje de Meta; si no queda claro, probá el mismo pedido en el Explorador de la "
                     "Graph API (developers.facebook.com/tools/explorer)")


def _parecido(valor: str, opciones: list[str]) -> str | None:
    cercanos = difflib.get_close_matches(valor, opciones, n=1, cutoff=0.4)
    return cercanos[0] if cercanos else None


def _pedir(http: httpx.Client, servicio: str, metodo: str, url: str, **kw) -> httpx.Response | Resultado:
    try:
        return http.request(metodo, url, **kw)
    except httpx.HTTPError as e:
        return Resultado(servicio, FALTA, f"sin conexión ({type(e).__name__}: {e})",
                         "revisá la conexión a internet de esta máquina (o el proxy/firewall) y volvé a probar")


# ---------------------------------------------------------------------- configuración local
def revisar_local(config: Config) -> list[Resultado]:
    """Lo que se puede revisar sin internet: secretos de los webhooks y qué falta para cada parte."""
    r = []
    usa_meta = bool(config.whatsapp_token or config.whatsapp_phone_number_id or config.meta_page_token)
    if usa_meta and not config.meta_app_secret:
        r.append(Resultado("Webhook de Meta", FALTA, "falta META_APP_SECRET: se rechazarían todos los avisos de Meta",
                           "copiá la 'Clave secreta de la app' (developers.facebook.com > tu app > Configuración > "
                           "Básica) en META_APP_SECRET="))
    if usa_meta and not config.meta_verify_token:
        r.append(Resultado("Webhook de Meta", FALTA, "falta META_VERIFY_TOKEN: Meta no puede registrar el webhook",
                           "poné META_VERIFY_TOKEN=leads-verificacion-1 (o cualquier texto) y usá el MISMO texto al "
                           "registrar el webhook en Meta"))
    if config.typeform_secreto:
        r.append(Resultado("Typeform", AVISO, "TYPEFORM_SECRETO cargado (Typeform no tiene un pedido de prueba sin "
                           "token): confirmalo con un envío real",
                           "en Typeform: Connect > Webhooks > View deliveries > mandá una respuesta de prueba y "
                           "fijate que el lead aparezca en /admin/leads"))
    if not config.admin_clave:
        r.append(Resultado("Tablero", AVISO, "sin ADMIN_CLAVE el tablero /admin queda apagado",
                           "poné ADMIN_CLAVE= con 12 caracteres o más (generala con: python -c \"import secrets; "
                           "print(secrets.token_urlsafe(18))\")"))
    if config.whatsapp_token and not config.vendedor_telefono:
        r.append(Resultado("Aviso al vendedor", AVISO, "falta VENDEDOR_TELEFONO: no se avisa de los leads calientes",
                           "poné VENDEDOR_TELEFONO=549 + código de área sin 0 + número sin 15 (ej. 5491158973378)"))
    return r


# ---------------------------------------------------------------------- WhatsApp y Meta
def revisar_whatsapp(config: Config, http: httpx.Client) -> list[Resultado]:
    s = "WhatsApp"
    if not (config.whatsapp_token and config.whatsapp_phone_number_id):
        falta = "WHATSAPP_TOKEN" if not config.whatsapp_token else "WHATSAPP_PHONE_NUMBER_ID"
        return [Resultado(s, FALTA, f"está a medio configurar: falta {falta}",
                          f"completá {falta}= (WhatsApp > Configuración de la API en developers.facebook.com)")]
    base = f"{config.graph_url.rstrip('/')}/{config.graph_version}"
    auth = {"Authorization": f"Bearer {config.whatsapp_token}"}
    r = _pedir(http, s, "GET", f"{base}/{config.whatsapp_phone_number_id}", headers=auth,
               params={"fields": "display_phone_number,verified_name,quality_rating"})
    if isinstance(r, Resultado):
        return [r]
    if r.status_code >= 400:
        return [_resultado_graph(s, r, "WHATSAPP_TOKEN", "WHATSAPP_PHONE_NUMBER_ID", config.whatsapp_phone_number_id,
                                 "whatsapp_business_messaging y whatsapp_business_management")]
    datos = _cuerpo(r)
    resultados = [Resultado(s, OK, f"número {datos.get('display_phone_number', '?')} "
                            f"({datos.get('verified_name', 'sin nombre')}), calidad {datos.get('quality_rating', '?')}")]
    resultados += revisar_plantillas(config, http)
    return resultados


def _parametros(componentes: list) -> int:
    cuerpo = next((c for c in componentes or [] if isinstance(c, dict) and str(c.get("type")).upper() == "BODY"), {})
    return len(set(re.findall(r"\{\{\s*(\d+)\s*\}\}", str(cuerpo.get("text") or ""))))


def revisar_plantillas(config: Config, http: httpx.Client) -> list[Resultado]:
    s = "Plantillas de WhatsApp"
    if not config.whatsapp_cuenta_id:
        return [Resultado(s, AVISO, "no se revisaron (falta WHATSAPP_CUENTA_ID): si una plantilla no está aprobada "
                          "o el idioma no coincide, el primer mensaje a cada lead falla",
                          "poné WHATSAPP_CUENTA_ID= con el 'Identificador de la cuenta de WhatsApp Business' "
                          "(WhatsApp > Configuración de la API) y volvé a correr la verificación")]
    base = f"{config.graph_url.rstrip('/')}/{config.graph_version}/{config.whatsapp_cuenta_id}/message_templates"
    auth = {"Authorization": f"Bearer {config.whatsapp_token}"}
    resultados = []
    for campo, cantidad in PARAMETROS_PLANTILLAS.items():
        nombre, variable = getattr(config, campo), campo.upper()
        r = _pedir(http, s, "GET", base, headers=auth, params={"name": nombre})
        if isinstance(r, Resultado):
            return resultados + [r]
        if r.status_code >= 400:
            return resultados + [_resultado_graph(s, r, "WHATSAPP_TOKEN", "WHATSAPP_CUENTA_ID",
                                                  config.whatsapp_cuenta_id, "whatsapp_business_management")]
        todas = [p for p in _cuerpo(r).get("data") or [] if isinstance(p, dict)]
        mismas = [p for p in todas if p.get("name") == nombre]
        if not mismas:
            otras = sorted({str(p.get("name")) for p in todas})
            cercana = _parecido(nombre, otras)
            arreglo = (f"poné {variable}={cercana}" if cercana else
                       f"creá en Meta la plantilla '{nombre}' con el texto sugerido del README ({cantidad} parámetros) "
                       "y esperá la aprobación")
            resultados.append(Resultado(s, FALTA, f"no existe la plantilla '{nombre}' ({variable})", arreglo))
            continue
        plantilla = next((p for p in mismas if p.get("language") == config.idioma_plantillas), None)
        if plantilla is None:
            idioma = str(mismas[0].get("language"))
            resultados.append(Resultado(s, FALTA, f"'{nombre}' existe en idioma {idioma}, no en "
                                        f"{config.idioma_plantillas} (Meta rechaza el envío con el idioma equivocado)",
                                        f"poné IDIOMA_PLANTILLAS={idioma}"))
            continue
        estado = str(plantilla.get("status") or "?").upper()
        if estado != "APPROVED":
            paso = ("esperá la aprobación de Meta (de minutos a un día)" if estado in ("PENDING", "IN_APPEAL") else
                    "corregí el texto en el Administrador de WhatsApp y mandala de nuevo a revisión")
            resultados.append(Resultado(s, FALTA, f"'{nombre}' está {estado}, no aprobada", paso))
            continue
        hay = _parametros(plantilla.get("components") or [])
        if hay != cantidad:
            resultados.append(Resultado(s, FALTA, f"'{nombre}' tiene {hay} parámetros y el sistema manda {cantidad}",
                                        f"creá otra plantilla con {cantidad} parámetros ({{{{1}}}} a {{{{{cantidad}}}}}, "
                                        "texto sugerido en el README) y poné su nombre en " + variable + "="))
            continue
        resultados.append(Resultado(s, OK, f"'{nombre}' aprobada en {config.idioma_plantillas}, categoría "
                                    f"{str(plantilla.get('category') or '?').lower()}, {hay} parámetros"))
    return resultados


def revisar_lead_ads(config: Config, http: httpx.Client) -> list[Resultado]:
    s = "Meta Lead Ads"
    r = _pedir(http, s, "GET", f"{config.graph_url.rstrip('/')}/{config.graph_version}/me",
               headers={"Authorization": f"Bearer {config.meta_page_token}"}, params={"fields": "id,name"})
    if isinstance(r, Resultado):
        return [r]
    if r.status_code >= 400:
        return [_resultado_graph(s, r, "META_PAGE_TOKEN", permisos="leads_retrieval, pages_manage_ads, "
                                 "pages_show_list, pages_read_engagement, pages_manage_metadata y ads_management")]
    datos = _cuerpo(r)
    return [Resultado(s, OK, f"token de la página '{datos.get('name', '?')}' (id {datos.get('id', '?')})"),
            Resultado(s, AVISO, "el permiso leads_retrieval solo se confirma leyendo un lead",
                      "creá un lead de prueba en developers.facebook.com/tools/lead-ads-testing y fijate que aparezca "
                      "en /admin/leads (si el log dice 'Graph API respondió 403', falta leads_retrieval)")]


# ---------------------------------------------------------------------- CRM
def revisar_hubspot(config: Config, http: httpx.Client) -> list[Resultado]:
    s, base = "HubSpot", config.hubspot_url.rstrip("/")
    auth = {"Authorization": f"Bearer {config.hubspot_token}"}
    r = _pedir(http, s, "GET", f"{base}/crm/v3/objects/contacts", headers=auth, params={"limit": 1})
    if isinstance(r, Resultado):
        return [r]
    if r.status_code == 401:
        return [Resultado(s, FALTA, "el token no sirve (401)",
                          "copiá de nuevo el token de la app privada (Configuración > Integraciones > Apps privadas > "
                          "Ver token) en HUBSPOT_TOKEN=")]
    if r.status_code == 403:
        return [Resultado(s, FALTA, "al token le faltan permisos (403)",
                          "en la app privada marcá los scopes crm.objects.contacts.read y crm.objects.contacts.write, "
                          "guardá y copiá el token nuevo en HUBSPOT_TOKEN=")]
    if r.status_code >= 400:
        return [Resultado(s, FALTA, f"HubSpot respondió {r.status_code}: {r.text[:200]}",
                          "probá de nuevo en unos minutos; si sigue, revisá status.hubspot.com")]
    resultados = [Resultado(s, OK, "token válido, puede leer contactos")]
    resultados += _hubspot_estado(base, auth, http)
    if config.hubspot_propiedades_extra:
        for nombre, tipo in PROPIEDADES_EXTRA_HUBSPOT.items():
            r = _pedir(http, s, "GET", f"{base}/crm/v3/properties/contacts/{nombre}", headers=auth)
            if isinstance(r, Resultado):
                return resultados + [r]
            if r.status_code == 404:
                resultados.append(Resultado(s, FALTA, f"no existe la propiedad '{nombre}' (HUBSPOT_PROPIEDADES_EXTRA=si)",
                                            f"creá en HubSpot la propiedad de contacto con nombre interno {nombre}, "
                                            f"tipo {tipo} (o poné HUBSPOT_PROPIEDADES_EXTRA=no)"))
            elif r.status_code >= 400:
                resultados.append(Resultado(s, AVISO, f"no se pudo leer la propiedad '{nombre}' ({r.status_code})",
                                            "volvé a correr la verificación en unos minutos"))
    return resultados


def _hubspot_estado(base: str, auth: dict, http: httpx.Client) -> list[Resultado]:
    """Los valores internos de hs_lead_status se pueden cambiar en cada cuenta: se comparan con ESTADO_HUBSPOT."""
    s = "HubSpot"
    r = _pedir(http, s, "GET", f"{base}/crm/v3/properties/contacts/hs_lead_status", headers=auth)
    if isinstance(r, Resultado):
        return [r]
    if r.status_code >= 400:
        return [Resultado(s, AVISO, f"no se pudo leer la propiedad hs_lead_status ({r.status_code})",
                          "agregá a la app privada el scope crm.schemas.contacts.read y volvé a correr la verificación")]
    opciones = [str(o.get("value")) for o in _cuerpo(r).get("options") or [] if isinstance(o, dict)]
    faltan = sorted(set(ESTADO_HUBSPOT.values()) - set(opciones))
    if not faltan:
        return [Resultado(s, OK, "los valores de 'Estado del lead' (hs_lead_status) coinciden con ESTADO_HUBSPOT")]
    cambios = [f"'{v}' por '{_parecido(v, opciones)}'" for v in faltan if _parecido(v, opciones)]
    arreglo = (f"en leads/crm.py, ESTADO_HUBSPOT, cambiá {', '.join(cambios)}" if len(cambios) == len(faltan) else
               f"en leads/crm.py, ESTADO_HUBSPOT, usá solo estos valores de la cuenta: {', '.join(opciones)}")
    return [Resultado(s, FALTA, f"la cuenta no tiene estos valores de hs_lead_status: {', '.join(faltan)} "
                      "(HubSpot respondería 400 al guardar)", arreglo)]


def revisar_pipedrive(config: Config, http: httpx.Client) -> list[Resultado]:
    s, base = "Pipedrive", config.pipedrive_url.rstrip("/")
    auth = {"x-api-token": config.pipedrive_token}
    r = _pedir(http, s, "GET", f"{base}/api/v1/users/me", headers=auth)
    if isinstance(r, Resultado):
        return [r]
    if r.status_code == 401:
        return [Resultado(s, FALTA, "el token no sirve (401)",
                          "copiá el token de Pipedrive (menú de la cuenta > Configuración personal > API) en "
                          "PIPEDRIVE_TOKEN=")]
    if r.status_code >= 400:
        return [Resultado(s, FALTA, f"Pipedrive respondió {r.status_code}: {r.text[:200]}",
                          "probá de nuevo en unos minutos; si sigue, revisá status.pipedrive.com")]
    datos = _cuerpo(r).get("data") or {}
    resultados = [Resultado(s, OK, f"token de {datos.get('name', '?')} en la empresa "
                            f"{datos.get('company_name') or datos.get('company_domain') or '?'}")]
    r = _pedir(http, s, "GET", f"{base}/api/v1/leads", headers=auth, params={"limit": 1})
    if isinstance(r, Resultado):
        return resultados + [r]
    if r.status_code == 403:
        resultados.append(Resultado(s, FALTA, "el usuario del token no puede ver leads (403)",
                                    "en Pipedrive, Configuración de la empresa > Permisos: dale al usuario acceso a "
                                    "Leads, o usá el token de un administrador"))
    elif r.status_code >= 400:
        resultados.append(Resultado(s, FALTA, f"leer leads respondió {r.status_code}: {r.text[:200]}",
                                    "revisá que la cuenta tenga la Bandeja de leads activa"))
    else:
        resultados.append(Resultado(s, OK, "puede leer la Bandeja de leads"))
    return resultados


def _correo_cuenta(ruta: Path) -> str:
    try:
        return str(json.loads(ruta.read_text(encoding="utf-8")).get("client_email") or "")
    except (OSError, ValueError, AttributeError):
        return ""


def revisar_sheets(config: Config, http: httpx.Client, obtener_token: Callable[[], str] | None = None) -> list[Resultado]:
    s = "Google Sheets"
    ruta = config.google_credenciales
    if not ruta or not Path(ruta).exists():
        return [Resultado(s, FALTA, f"no existe el JSON de la cuenta de servicio ({ruta or 'GOOGLE_CREDENCIALES vacío'})",
                          "bajá la clave JSON de la cuenta de servicio (Google Cloud > IAM > Cuentas de servicio > "
                          "Claves > Agregar clave > JSON), guardala fuera de git y poné GOOGLE_CREDENCIALES=ruta/al.json")]
    correo = _correo_cuenta(Path(ruta))
    if not correo:
        return [Resultado(s, FALTA, f"{ruta} no es el JSON de una cuenta de servicio (no tiene client_email)",
                          "bajá de nuevo la clave en formato JSON de la cuenta de servicio (no el de OAuth)")]
    try:
        if obtener_token is None:
            from .crm import token_cuenta_de_servicio  # noqa: PLC0415
            obtener_token = token_cuenta_de_servicio(ruta)
        token = obtener_token()
    except Exception as e:  # noqa: BLE001 - google-auth tira varios tipos
        return [Resultado(s, FALTA, f"Google no dio un token con ese JSON ({type(e).__name__}: {str(e)[:150]})",
                          "la clave pudo haberse borrado: generá una clave JSON nueva para la cuenta de servicio")]
    r = _pedir(http, s, "GET", f"https://sheets.googleapis.com/v4/spreadsheets/{config.sheets_id}",
               headers={"Authorization": f"Bearer {token}"}, params={"fields": "properties.title,sheets.properties.title"})
    if isinstance(r, Resultado):
        return [r]
    if r.status_code == 403:
        if "SERVICE_DISABLED" in r.text or "has not been used" in r.text:
            return [Resultado(s, FALTA, "la API de Google Sheets está apagada en el proyecto de la cuenta de servicio",
                              "en console.cloud.google.com > APIs y servicios > Biblioteca, buscá 'Google Sheets API' "
                              "y tocá Habilitar (tarda unos minutos)")]
        return [Resultado(s, FALTA, "la cuenta de servicio no tiene acceso a la planilla (403)",
                          f"en la planilla tocá Compartir y agregá {correo} como Editor")]
    if r.status_code == 404:
        return [Resultado(s, FALTA, f"no existe una planilla con SHEETS_ID={config.sheets_id}",
                          "copiá en SHEETS_ID lo que está entre /d/ y /edit en la URL de la planilla")]
    if r.status_code >= 400:
        return [Resultado(s, FALTA, f"Google respondió {r.status_code}: {r.text[:200]}",
                          "probá de nuevo en unos minutos")]
    datos = _cuerpo(r)
    hojas = [str((h.get("properties") or {}).get("title")) for h in datos.get("sheets") or [] if isinstance(h, dict)]
    if config.sheets_hoja not in hojas:
        cercana = _parecido(config.sheets_hoja, hojas)
        arreglo = (f"poné SHEETS_HOJA={cercana}" if cercana else
                   f"creá en la planilla una pestaña llamada {config.sheets_hoja} (o poné SHEETS_HOJA={hojas[0]})"
                   if hojas else f"creá en la planilla una pestaña llamada {config.sheets_hoja}")
        return [Resultado(s, FALTA, f"la planilla no tiene la pestaña '{config.sheets_hoja}' (hay: {', '.join(hojas)})",
                          arreglo)]
    titulo = (datos.get("properties") or {}).get("title", "?")
    return [Resultado(s, OK, f"planilla '{titulo}', pestaña '{config.sheets_hoja}' accesible para {correo}"),
            Resultado(s, AVISO, "la lectura no prueba el permiso de escritura",
                      f"confirmá que {correo} figure como Editor (no Lector) en Compartir")]


# ---------------------------------------------------------------------- IA
def revisar_anthropic(config: Config, http: httpx.Client) -> list[Resultado]:
    s, base = "Anthropic (IA)", config.anthropic_url.rstrip("/")
    auth = {"x-api-key": config.anthropic_api_key, "anthropic-version": "2023-06-01"}
    r = _pedir(http, s, "GET", f"{base}/v1/models/{config.anthropic_modelo}", headers=auth)
    if isinstance(r, Resultado):
        return [r]
    if r.status_code == 401:
        return [Resultado(s, FALTA, "la clave no sirve (401)",
                          "creá una clave en platform.claude.com > API keys y pegala en ANTHROPIC_API_KEY=")]
    if r.status_code == 403:
        return [Resultado(s, FALTA, "la clave no tiene permiso (403)",
                          "revisá en la consola que la clave sea del workspace correcto y que tenga acceso al modelo")]
    if r.status_code == 404:
        lista = _pedir(http, s, "GET", f"{base}/v1/models", headers=auth, params={"limit": 100})
        ids = [] if isinstance(lista, Resultado) else [str(m.get("id")) for m in _cuerpo(lista).get("data") or []
                                                         if isinstance(m, dict)]
        sugerido = MODELO_ANTHROPIC_SUGERIDO if MODELO_ANTHROPIC_SUGERIDO in ids or not ids else \
            (_parecido(config.anthropic_modelo, ids) or ids[0])
        return [Resultado(s, FALTA, f"no existe el modelo '{config.anthropic_modelo}'",
                          f"poné ANTHROPIC_MODELO={sugerido}")]
    if r.status_code >= 400:
        return [Resultado(s, FALTA, f"Anthropic respondió {r.status_code}: {r.text[:200]}",
                          "si es 402, cargá crédito en la consola; si no, probá de nuevo en unos minutos")]
    datos = _cuerpo(r)
    ciclo = datos.get("lifecycle") or "active"
    if ciclo != "active":
        return [Resultado(s, AVISO if ciclo == "deprecated" else FALTA,
                          f"el modelo '{config.anthropic_modelo}' está {ciclo}",
                          f"poné ANTHROPIC_MODELO={MODELO_ANTHROPIC_SUGERIDO}")]
    return [Resultado(s, OK, f"clave válida, modelo {datos.get('display_name') or config.anthropic_modelo}"),
            Resultado(s, AVISO, "la lectura no prueba que haya crédito", "poné un tope de gasto en la consola")]


def revisar_openai(config: Config, http: httpx.Client) -> list[Resultado]:
    s, base = "OpenAI (IA)", config.openai_url.rstrip("/")
    auth = {"Authorization": f"Bearer {config.openai_api_key}"}
    r = _pedir(http, s, "GET", f"{base}/v1/models/{config.openai_modelo}", headers=auth)
    if isinstance(r, Resultado):
        return [r]
    if r.status_code == 401:
        return [Resultado(s, FALTA, "la clave no sirve (401)",
                          "creá una clave en platform.openai.com > API keys y pegala en OPENAI_API_KEY=")]
    if r.status_code == 404:
        lista = _pedir(http, s, "GET", f"{base}/v1/models", headers=auth)
        ids = [] if isinstance(lista, Resultado) else [str(m.get("id")) for m in _cuerpo(lista).get("data") or []
                                                         if isinstance(m, dict)]
        sugerido = _parecido(config.openai_modelo, ids)
        arreglo = (f"poné OPENAI_MODELO={sugerido}" if sugerido else
                   "poné en OPENAI_MODELO un modelo de platform.openai.com/docs/models")
        return [Resultado(s, FALTA, f"no existe el modelo '{config.openai_modelo}' (o la cuenta no tiene acceso)", arreglo)]
    if r.status_code >= 400:
        return [Resultado(s, FALTA, f"OpenAI respondió {r.status_code}: {r.text[:200]}",
                          "si es 429 por 'insufficient_quota', cargá crédito; si no, probá de nuevo en unos minutos")]
    return [Resultado(s, OK, f"clave válida, modelo {config.openai_modelo}"),
            Resultado(s, AVISO, "la lectura no prueba que haya crédito", "poné un tope de gasto en la consola")]


# ---------------------------------------------------------------------- todo junto
def verificar(config: Config, http: httpx.Client, token_sheets: Callable[[], str] | None = None) -> list[Resultado]:
    resultados = revisar_local(config)
    if config.whatsapp_token or config.whatsapp_phone_number_id:
        resultados += revisar_whatsapp(config, http)
    else:
        resultados.append(Resultado("WhatsApp", AVISO, "sin configurar: los mensajes solo se ven en el log",
                                    "completá WHATSAPP_TOKEN y WHATSAPP_PHONE_NUMBER_ID"))
    if config.meta_page_token:
        resultados += revisar_lead_ads(config, http)
    revisar_crm = {"hubspot": revisar_hubspot, "pipedrive": revisar_pipedrive}
    if config.crm in revisar_crm:
        resultados += revisar_crm[config.crm](config, http)
    elif config.crm == "sheets":
        resultados += revisar_sheets(config, http, token_sheets)
    if config.proveedor_ia == "anthropic":
        resultados += revisar_anthropic(config, http)
    elif config.proveedor_ia == "openai":
        resultados += revisar_openai(config, http)
    return resultados


def informe(resultados: list[Resultado]) -> str:
    faltan = sum(r.estado == FALTA for r in resultados)
    avisos = sum(r.estado == AVISO for r in resultados)
    pie = ("Todo lo activado responde. Siguiente paso: un lead de prueba de cada fuente." if not faltan else
           f"Faltan {faltan} cosa(s): arreglá cada una con el paso indicado y volvé a correr la verificación.")
    return "\n".join([r.texto() for r in resultados] + ["", f"{pie} ({avisos} aviso(s))"])


def main(argv: list[str] | None = None, http: httpx.Client | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verifica la conexión real con cada servicio (solo lectura).")
    parser.add_argument("--env", default=str(RAIZ / ".env"), help="archivo .env a usar (por defecto el de la carpeta)")
    args = parser.parse_args(argv)
    try:
        config = Config.desde_entorno(args.env)
        negocio_mod.cargar(config.negocio)
    except ValueError as e:
        print(f"[FALTA] Configuración: {e}")
        return 1
    with (http or httpx.Client(timeout=httpx.Timeout(15, connect=5))) as cliente:
        resultados = verificar(config, cliente)
    print(informe(resultados))
    return 1 if any(r.estado == FALTA for r in resultados) else 0


if __name__ == "__main__":
    sys.exit(main())
