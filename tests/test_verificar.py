"""`python -m leads.verificar`: primera conexión real, solo lectura. Las respuestas imitan las de cada API según su
documentación (revisada el 12-12-2026): errores de Graph API con code 190/100/10, 401/403/404 de HubSpot, Pipedrive,
Google, Anthropic y OpenAI."""

import json

import httpx
import pytest

from leads.config import RAIZ, Config
from leads.verificar import AVISO, FALTA, OK, informe, main, verificar

PHONE_ID = "106540352242922"
WABA = "102290129340398"


def config(**kw) -> Config:
    return Config(negocio=RAIZ / "negocio.json", meta_app_secret="s", meta_verify_token="v", admin_clave="x" * 12,
                  **kw)


def cliente(rutas: dict, pedidos: list | None = None) -> httpx.Client:
    """rutas: {(método, path): (status, json)} o una función request -> Response."""
    def manejar(request: httpx.Request) -> httpx.Response:
        if pedidos is not None:
            pedidos.append(request)
        clave = (request.method, request.url.path)
        if clave not in rutas:
            return httpx.Response(599, json={"sin_ruta": request.url.path})
        valor = rutas[clave]
        status, cuerpo = valor(request) if callable(valor) else valor
        return httpx.Response(status, json=cuerpo)
    return httpx.Client(transport=httpx.MockTransport(manejar))


def por_servicio(resultados, servicio):
    return [r for r in resultados if r.servicio.startswith(servicio)]


def error_graph(codigo, mensaje="Error", tipo="OAuthException"):
    return {"error": {"message": mensaje, "type": tipo, "code": codigo, "fbtrace_id": "AbC"}}


def plantilla(nombre, params, idioma="es_AR", estado="APPROVED"):
    texto = " ".join(f"{{{{{i}}}}}" for i in range(1, params + 1))
    return {"name": nombre, "language": idioma, "status": estado, "category": "MARKETING", "id": "1",
            "components": [{"type": "BODY", "text": f"Hola {texto}"}]}


def rutas_plantillas(sobre=None):
    datos = {"primer_contacto_lead": plantilla("primer_contacto_lead", 2),
             "seguimiento_lead": plantilla("seguimiento_lead", 2),
             "aviso_lead_caliente": plantilla("aviso_lead_caliente", 4)}
    datos.update(sobre or {})

    def responder(request):
        nombre = request.url.params.get("name")
        return 200, {"data": [d for d in datos.values() if d and d["name"] == nombre] or
                     [d for d in datos.values() if d and nombre[:5] in d["name"]]}
    return {("GET", f"/v27.0/{WABA}/message_templates"): responder}


NUMERO_OK = {("GET", f"/v27.0/{PHONE_ID}"): (200, {"display_phone_number": "54 9 11 5897-3378",
                                                    "verified_name": "Climatiza Sur", "quality_rating": "GREEN",
                                                    "id": PHONE_ID})}


# ------------------------------------------------------------------------------------------ qué se revisa
def test_sin_nada_activado_no_hace_ningun_pedido():
    pedidos = []
    r = verificar(config(), cliente({}, pedidos))
    assert pedidos == []
    assert not [x for x in r if x.estado == FALTA]


def test_whatsapp_y_plantillas_bien_es_todo_ok_y_solo_get():
    pedidos = []
    c = config(whatsapp_token="EAAG", whatsapp_phone_number_id=PHONE_ID, whatsapp_cuenta_id=WABA,
               vendedor_telefono="5491199999999")
    r = verificar(c, cliente({**NUMERO_OK, **rutas_plantillas()}, pedidos))
    wa = por_servicio(r, "WhatsApp") + por_servicio(r, "Plantillas")
    assert [x.estado for x in wa] == [OK, OK, OK, OK], informe(r)
    assert "Climatiza Sur" in wa[0].detalle
    assert {p.method for p in pedidos} == {"GET"}
    assert all(p.headers["Authorization"] == "Bearer EAAG" for p in pedidos)


def test_token_de_whatsapp_vencido_dice_como_generar_uno_permanente():
    rutas = {("GET", f"/v27.0/{PHONE_ID}"): (401, error_graph(190, "Error validating access token: Session has expired"))}
    r = verificar(config(whatsapp_token="viejo", whatsapp_phone_number_id=PHONE_ID), cliente(rutas))
    (wa,) = por_servicio(r, "WhatsApp")
    assert wa.estado == FALTA and "vencido" in wa.detalle
    assert "WHATSAPP_TOKEN=" in wa.arreglo and "usuario del sistema" in wa.arreglo


def test_id_de_numero_equivocado():
    rutas = {("GET", f"/v27.0/{PHONE_ID}"): (400, error_graph(100, "Unsupported get request. Object with ID does not exist",
                                                              "GraphMethodException"))}
    r = verificar(config(whatsapp_token="t", whatsapp_phone_number_id=PHONE_ID), cliente(rutas))
    (wa,) = por_servicio(r, "WhatsApp")
    assert wa.estado == FALTA and "WHATSAPP_PHONE_NUMBER_ID" in wa.arreglo


def test_sin_cuenta_de_whatsapp_no_revisa_plantillas_y_avisa_que_falta():
    r = verificar(config(whatsapp_token="t", whatsapp_phone_number_id=PHONE_ID), cliente(NUMERO_OK))
    (p,) = por_servicio(r, "Plantillas")
    assert p.estado == AVISO and "WHATSAPP_CUENTA_ID=" in p.arreglo


@pytest.mark.parametrize("sobre, detalle, arreglo", [
    ({"primer_contacto_lead": plantilla("primer_contacto_lead", 2, idioma="es")}, "idioma es", "IDIOMA_PLANTILLAS=es"),
    ({"seguimiento_lead": plantilla("seguimiento_lead", 2, estado="PENDING")}, "PENDING", "esperá la aprobación"),
    ({"seguimiento_lead": plantilla("seguimiento_lead", 2, estado="REJECTED")}, "REJECTED", "corregí el texto"),
    ({"aviso_lead_caliente": plantilla("aviso_lead_caliente", 3)}, "3 parámetros", "4 parámetros"),
    ({"aviso_lead_caliente": None, "otra": plantilla("aviso_lead_calientes", 4)}, "no existe",
     "PLANTILLA_AVISO_VENDEDOR=aviso_lead_calientes"),
])
def test_problemas_de_plantillas_con_el_arreglo_exacto(sobre, detalle, arreglo):
    c = config(whatsapp_token="t", whatsapp_phone_number_id=PHONE_ID, whatsapp_cuenta_id=WABA)
    r = verificar(c, cliente({**NUMERO_OK, **rutas_plantillas(sobre)}))
    malas = [x for x in por_servicio(r, "Plantillas") if x.estado == FALTA]
    assert len(malas) == 1, informe(r)
    assert detalle in malas[0].detalle and arreglo in malas[0].arreglo


def test_sin_internet_no_explota():
    def caido(request):
        raise httpx.ConnectError("getaddrinfo failed", request=request)
    http = httpx.Client(transport=httpx.MockTransport(caido))
    r = verificar(config(whatsapp_token="t", whatsapp_phone_number_id=PHONE_ID), http)
    (wa,) = por_servicio(r, "WhatsApp")
    assert wa.estado == FALTA and "sin conexión" in wa.detalle and "internet" in wa.arreglo


def test_lead_ads_token_de_pagina_ok_y_sin_permiso():
    rutas = {("GET", "/v27.0/me"): (200, {"id": "1234", "name": "Climatiza Sur"})}
    r = por_servicio(verificar(config(meta_page_token="p"), cliente(rutas)), "Meta Lead Ads")
    assert r[0].estado == OK and "Climatiza Sur" in r[0].detalle
    assert r[1].estado == AVISO and "lead-ads-testing" in r[1].arreglo
    rutas = {("GET", "/v27.0/me"): (403, error_graph(200, "Requires pages_read_engagement permission"))}
    (x,) = por_servicio(verificar(config(meta_page_token="p"), cliente(rutas)), "Meta Lead Ads")
    assert x.estado == FALTA and "leads_retrieval" in x.arreglo and "META_PAGE_TOKEN=" in x.arreglo


def test_falta_secreto_de_meta_si_se_usa_whatsapp():
    c = Config(negocio=RAIZ / "negocio.json", whatsapp_token="t", whatsapp_phone_number_id=PHONE_ID)
    r = verificar(c, cliente(NUMERO_OK))
    assert any(x.estado == FALTA and "META_APP_SECRET=" in x.arreglo for x in r)
    assert any(x.estado == FALTA and "META_VERIFY_TOKEN=" in x.arreglo for x in r)


# ------------------------------------------------------------------------------------------ HubSpot
ESTADOS_HS = ["NEW", "OPEN", "IN_PROGRESS", "OPEN_DEAL", "UNQUALIFIED", "ATTEMPTED_TO_CONTACT", "CONNECTED", "BAD_TIMING"]


def rutas_hubspot(opciones=ESTADOS_HS, contactos=(200, {"results": []}), extra=()):
    rutas = {("GET", "/crm/v3/objects/contacts"): contactos,
             ("GET", "/crm/v3/properties/contacts/hs_lead_status"): (200, {
                 "name": "hs_lead_status", "type": "enumeration",
                 "options": [{"label": o.title(), "value": o, "hidden": False} for o in opciones]})}
    for nombre in extra:
        rutas[("GET", f"/crm/v3/properties/contacts/{nombre}")] = (200, {"name": nombre})
    return rutas


def test_hubspot_bien():
    r = por_servicio(verificar(config(crm="hubspot", hubspot_token="pat"), cliente(rutas_hubspot())), "HubSpot")
    assert [x.estado for x in r] == [OK, OK]


@pytest.mark.parametrize("status, texto", [(401, "HUBSPOT_TOKEN="), (403, "crm.objects.contacts.read")])
def test_hubspot_token_malo_o_sin_scopes(status, texto):
    cuerpo = {"status": "error", "message": "Authentication credentials not found.", "category": "INVALID_AUTHENTICATION",
              "correlationId": "a43683b0-5717-4ceb-80b4-104d02915d8c"}
    rutas = rutas_hubspot(contactos=(status, cuerpo))
    (x,) = por_servicio(verificar(config(crm="hubspot", hubspot_token="pat"), cliente(rutas)), "HubSpot")
    assert x.estado == FALTA and texto in x.arreglo


def test_hubspot_cuenta_con_valores_de_estado_cambiados_dice_cual_poner():
    """Los valores internos de hs_lead_status no están en la documentación y cada cuenta los puede editar."""
    opciones = [o if o != "CONNECTED" else "CONNECTED_1" for o in ESTADOS_HS]
    r = por_servicio(verificar(config(crm="hubspot", hubspot_token="pat"), cliente(rutas_hubspot(opciones))), "HubSpot")
    assert r[1].estado == FALTA and "CONNECTED" in r[1].detalle
    assert "cambiá 'CONNECTED' por 'CONNECTED_1'" in r[1].arreglo


def test_hubspot_propiedades_extra_que_faltan():
    rutas = rutas_hubspot(extra=["lead_puntaje", "lead_temperatura", "lead_motivo"])  # falta lead_fuente
    rutas[("GET", "/crm/v3/properties/contacts/lead_fuente")] = (404, {
        "status": "error", "message": "Unable to find property lead_fuente", "category": "OBJECT_NOT_FOUND"})
    c = config(crm="hubspot", hubspot_token="pat", hubspot_propiedades_extra=True)
    r = [x for x in por_servicio(verificar(c, cliente(rutas)), "HubSpot") if x.estado == FALTA]
    assert len(r) == 1 and "lead_fuente" in r[0].arreglo and "HUBSPOT_PROPIEDADES_EXTRA=no" in r[0].arreglo


# ------------------------------------------------------------------------------------------ Pipedrive
def test_pipedrive_bien_y_token_malo():
    rutas = {("GET", "/api/v1/users/me"): (200, {"success": True, "data": {"id": 1, "name": "Juan",
                                                                         "company_name": "Mudanzas SA"}}),
             ("GET", "/api/v1/leads"): (200, {"success": True, "data": []})}
    pedidos = []
    r = por_servicio(verificar(config(crm="pipedrive", pipedrive_token="tok"), cliente(rutas, pedidos)), "Pipedrive")
    assert [x.estado for x in r] == [OK, OK] and "Mudanzas SA" in r[0].detalle
    assert all(p.headers["x-api-token"] == "tok" and "tok" not in str(p.url) for p in pedidos)  # nunca en la URL
    rutas = {("GET", "/api/v1/users/me"): (401, {"success": False, "error": "unauthorized access", "errorCode": 401})}
    (x,) = por_servicio(verificar(config(crm="pipedrive", pipedrive_token="tok"), cliente(rutas)), "Pipedrive")
    assert x.estado == FALTA and "PIPEDRIVE_TOKEN=" in x.arreglo


# ------------------------------------------------------------------------------------------ Google Sheets
@pytest.fixture
def json_cuenta(tmp_path):
    ruta = tmp_path / "cuenta.json"
    ruta.write_text(json.dumps({"type": "service_account", "client_email": "leads@proyecto.iam.gserviceaccount.com"}))
    return ruta


def sheets(json_cuenta, respuesta, hoja="Leads"):
    c = config(crm="sheets", sheets_id="1AbC", sheets_hoja=hoja, google_credenciales=json_cuenta)
    rutas = {("GET", "/v4/spreadsheets/1AbC"): respuesta}
    return por_servicio(verificar(c, cliente(rutas), token_sheets=lambda: "ya29.x"), "Google Sheets")


def test_sheets_bien(json_cuenta):
    r = sheets(json_cuenta, (200, {"properties": {"title": "Leads 2026"},
                                   "sheets": [{"properties": {"title": "Leads"}}]}))
    assert r[0].estado == OK and "leads@proyecto" in r[0].detalle


def test_sheets_no_compartida_dice_el_email_exacto(json_cuenta):
    cuerpo = {"error": {"code": 403, "message": "The caller does not have permission", "status": "PERMISSION_DENIED"}}
    (x,) = sheets(json_cuenta, (403, cuerpo))
    assert x.estado == FALTA and "agregá leads@proyecto.iam.gserviceaccount.com como Editor" in x.arreglo


def test_sheets_api_apagada(json_cuenta):
    cuerpo = {"error": {"code": 403, "message": "Google Sheets API has not been used in project 123 before or it is "
                        "disabled.", "status": "PERMISSION_DENIED", "details": [{"reason": "SERVICE_DISABLED"}]}}
    (x,) = sheets(json_cuenta, (403, cuerpo))
    assert "Habilitar" in x.arreglo


def test_sheets_pestana_con_otro_nombre(json_cuenta):
    (x,) = sheets(json_cuenta, (200, {"sheets": [{"properties": {"title": "leads"}}, {"properties": {"title": "Hoja 1"}}]}))
    assert x.estado == FALTA and x.arreglo == "poné SHEETS_HOJA=leads"


def test_sheets_sin_json(tmp_path):
    c = config(crm="sheets", sheets_id="1AbC", google_credenciales=tmp_path / "no.json")
    (x,) = por_servicio(verificar(c, cliente({})), "Google Sheets")
    assert x.estado == FALTA and "GOOGLE_CREDENCIALES=" in x.arreglo


# ------------------------------------------------------------------------------------------ IA
def test_anthropic_bien_y_modelo_inexistente():
    info = {"type": "model", "id": "claude-haiku-5-5", "display_name": "Claude Haiku 5.5", "lifecycle": "active"}
    rutas = {("GET", "/v1/models/claude-haiku-5-5"): (200, info)}
    pedidos = []
    r = por_servicio(verificar(config(proveedor_ia="anthropic", anthropic_api_key="sk-ant"), cliente(rutas, pedidos)),
                     "Anthropic")
    assert r[0].estado == OK and "Haiku 5.5" in r[0].detalle
    assert pedidos[0].headers["x-api-key"] == "sk-ant" and pedidos[0].headers["anthropic-version"]
    no_existe = {"type": "error", "error": {"type": "not_found_error", "message": "model: claude-haiku-55"},
                 "request_id": "req_1"}
    rutas = {("GET", "/v1/models/claude-haiku-55"): (404, no_existe),
             ("GET", "/v1/models"): (200, {"data": [info, {**info, "id": "claude-sonnet-5-5"}]})}
    c = config(proveedor_ia="anthropic", anthropic_api_key="sk-ant", anthropic_modelo="claude-haiku-55")
    (x,) = por_servicio(verificar(c, cliente(rutas)), "Anthropic")
    assert x.estado == FALTA and x.arreglo == "poné ANTHROPIC_MODELO=claude-haiku-5-5"


def test_anthropic_clave_mala():
    cuerpo = {"type": "error", "error": {"type": "authentication_error", "message": "invalid x-api-key"}}
    rutas = {("GET", "/v1/models/claude-haiku-5-5"): (401, cuerpo)}
    (x,) = por_servicio(verificar(config(proveedor_ia="anthropic", anthropic_api_key="x"), cliente(rutas)), "Anthropic")
    assert x.estado == FALTA and "ANTHROPIC_API_KEY=" in x.arreglo


def test_openai_modelo_mal_escrito_sugiere_el_parecido():
    cuerpo = {"error": {"message": "The model 'gpt-41-mini' does not exist", "type": "invalid_request_error",
                        "code": "model_not_found"}}
    rutas = {("GET", "/v1/models/gpt-41-mini"): (404, cuerpo),
             ("GET", "/v1/models"): (200, {"data": [{"id": "gpt-4.1-mini"}, {"id": "gpt-4.1"}, {"id": "o3"}]})}
    c = config(proveedor_ia="openai", openai_api_key="sk", openai_modelo="gpt-41-mini")
    (x,) = por_servicio(verificar(c, cliente(rutas)), "OpenAI")
    assert x.arreglo == "poné OPENAI_MODELO=gpt-4.1-mini"
    cuerpo = {"error": {"message": "Incorrect API key provided", "type": "invalid_request_error", "code": "invalid_api_key"}}
    rutas = {("GET", "/v1/models/gpt-4.1-mini"): (401, cuerpo)}
    (x,) = por_servicio(verificar(config(proveedor_ia="openai", openai_api_key="sk"), cliente(rutas)), "OpenAI")
    assert "OPENAI_API_KEY=" in x.arreglo


# ------------------------------------------------------------------------------------------ comando
def test_comando_con_env_del_cliente(tmp_path, monkeypatch, capsys):
    for v in ("CRM", "PROVEEDOR_IA", "WHATSAPP_TOKEN", "WHATSAPP_PHONE_NUMBER_ID", "META_PAGE_TOKEN", "PIPEDRIVE_TOKEN",
              "META_APP_SECRET", "ADMIN_CLAVE"):
        monkeypatch.setenv(v, "x")  # así monkeypatch deja el entorno como estaba (load_dotenv escribe en os.environ)
        monkeypatch.delenv(v)
    env = tmp_path / ".env"
    env.write_text("CRM=pipedrive\nPIPEDRIVE_TOKEN=tok\nMETA_APP_SECRET=s\nADMIN_CLAVE=123456789012\n", encoding="utf-8")
    rutas = {("GET", "/api/v1/users/me"): (401, {"success": False, "error": "unauthorized access"})}
    codigo = main(["--env", str(env)], http=cliente(rutas))
    salida = capsys.readouterr().out
    assert codigo == 1 and "[FALTA] Pipedrive" in salida and "Arreglo: copiá el token" in salida


def test_comando_con_configuracion_rota_muestra_el_arreglo(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CRM", "hubspott")
    codigo = main(["--env", str(tmp_path / "no-existe.env")], http=cliente({}))
    assert codigo == 1 and "Arreglo: poné CRM=hubspot" in capsys.readouterr().out
