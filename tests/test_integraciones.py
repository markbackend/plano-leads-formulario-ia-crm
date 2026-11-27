"""Clientes de APIs externas contra httpx.MockTransport (formato de la documentación oficial), firmas y lectores."""

import base64
import hashlib
import hmac
import json
from datetime import datetime, timezone

import httpx
import pytest
from conftest import typeform

from leads import firmas, fuentes
from leads.crm import ErrorCRM, HubSpot, Pipedrive, Sheets, fila_sheets
from leads.ia import ErrorIA, ProveedorAnthropic, ProveedorOpenAI, parsear_salida
from leads.whatsapp import ClienteWhatsApp, ErrorWhatsApp, Plantilla, cuerpo_de, leer_mensajes

LEAD = {"id": 7, "nombre": "Ana Pérez", "telefono": "5491158973378", "email": "ana@mail.com", "estado": "calificado",
        "puntaje": 9, "temperatura": "caliente", "motivo": "necesita instalación", "fuente": "typeform", "crm_id": None,
        "creado": "2026-11-30T14:00:00Z", "actualizado": "2026-11-30T14:05:00Z",
        "datos": {"necesidad": "instalar split", "zona": "CABA", "urgencia": "alta", "presupuesto_monto": 500000}}


class Grabador:
    """Transporte falso: responde según (método, fragmento de ruta) y guarda los pedidos."""

    def __init__(self, rutas):
        self.rutas, self.pedidos = rutas, []

    def __call__(self, pedido: httpx.Request) -> httpx.Response:
        self.pedidos.append(pedido)
        for (metodo, fragmento), respuesta in self.rutas.items():
            if pedido.method == metodo and fragmento in str(pedido.url):
                r = respuesta(pedido) if callable(respuesta) else respuesta
                return r if isinstance(r, httpx.Response) else httpx.Response(200, json=r)
        return httpx.Response(404, json={"error": "ruta no simulada"})

    def http(self):
        return httpx.Client(transport=httpx.MockTransport(self))


def sin_dormir(_):
    return None


# ---------------------------------------------------------------------- HubSpot
def test_hubspot_upsert_por_email():
    g = Grabador({("POST", "/batch/upsert"): {"status": "COMPLETE", "results": [{"id": "901", "properties": {}}]}})
    crm_id = HubSpot("tok", http=g.http(), dormir=sin_dormir).guardar(LEAD)
    assert crm_id == "901"
    p = g.pedidos[0]
    assert p.headers["Authorization"] == "Bearer tok"
    cuerpo = json.loads(p.content)["inputs"][0]
    assert cuerpo["idProperty"] == "email" and cuerpo["id"] == "ana@mail.com"
    props = cuerpo["properties"]
    assert props["firstname"] == "Ana" and props["lastname"] == "Pérez" and props["phone"] == "+5491158973378"
    assert props["hs_lead_status"] == "IN_PROGRESS" and "lead_puntaje" not in props


def test_hubspot_propiedades_extra():
    g = Grabador({("POST", "/batch/upsert"): {"results": [{"id": "1"}]}})
    HubSpot("tok", propiedades_extra=True, http=g.http()).guardar(LEAD)
    props = json.loads(g.pedidos[0].content)["inputs"][0]["properties"]
    assert props["lead_puntaje"] == 9 and props["lead_temperatura"] == "caliente"


def test_hubspot_sin_email_busca_por_telefono_y_crea():
    g = Grabador({("POST", "/contacts/search"): {"total": 0, "results": []},
                  ("POST", "/crm/v3/objects/contacts"): httpx.Response(201, json={"id": "55"})})
    assert HubSpot("tok", http=g.http()).guardar({**LEAD, "email": None}) == "55"
    busqueda = json.loads(g.pedidos[0].content)
    assert busqueda["filterGroups"][0]["filters"][0] == {"propertyName": "phone", "operator": "EQ", "value": "+5491158973378"}


def test_hubspot_con_id_hace_patch_y_si_no_existe_recrea():
    g = Grabador({("PATCH", "/contacts/901"): httpx.Response(404, json={"message": "not found"}),
                  ("POST", "/batch/upsert"): {"results": [{"id": "902"}]}})
    assert HubSpot("tok", http=g.http()).guardar({**LEAD, "crm_id": "901"}) == "902"
    assert [p.method for p in g.pedidos] == ["PATCH", "POST"]


def test_hubspot_429_respeta_retry_after_y_401_no_reintenta():
    esperas, veces = [], []

    def limitado(_):
        veces.append(1)
        if len(veces) == 1:
            return httpx.Response(429, headers={"Retry-After": "3"}, json={"errorType": "RATE_LIMIT"})
        return {"results": [{"id": "1"}]}

    g = Grabador({("POST", "/batch/upsert"): limitado})
    assert HubSpot("tok", http=g.http(), dormir=esperas.append).guardar(LEAD) == "1" and esperas == [3.0]
    g = Grabador({("POST", "/batch/upsert"): httpx.Response(401, json={"message": "bad token"})})
    with pytest.raises(ErrorCRM) as e:
        HubSpot("tok", http=g.http(), dormir=sin_dormir).guardar(LEAD)
    assert not e.value.reintentable and len(g.pedidos) == 1


def test_hubspot_sin_token():
    with pytest.raises(ErrorCRM):
        HubSpot("")


# ---------------------------------------------------------------------- Pipedrive
def test_pipedrive_crea_persona_lead_y_una_nota():
    g = Grabador({("GET", "/api/v2/persons/search"): {"success": True, "data": {"items": []}},
                  ("POST", "/api/v2/persons"): {"success": True, "data": {"id": 31}},
                  ("POST", "/api/v1/leads"): {"success": True, "data": {"id": "uuid-lead"}},
                  ("POST", "/api/v1/notes"): {"success": True, "data": {"id": 1}},
                  ("PATCH", "/api/v1/leads/uuid-lead"): {"success": True, "data": {"id": "uuid-lead"}}})
    pd = Pipedrive("tok-pd", http=g.http(), dormir=sin_dormir)
    crm_id = pd.guardar(LEAD)
    assert crm_id == "31:uuid-lead:1"
    assert all(p.headers["x-api-token"] == "tok-pd" and "tok-pd" not in str(p.url) for p in g.pedidos)
    persona = json.loads(next(p for p in g.pedidos if p.url.path == "/api/v2/persons").content)
    assert persona["phones"][0]["value"] == "+5491158973378" and persona["emails"][0]["value"] == "ana@mail.com"
    lead = json.loads(next(p for p in g.pedidos if p.url.path == "/api/v1/leads").content)
    assert lead == {"title": "[caliente 9/10] Ana Pérez - instalar split", "person_id": 31}
    # Segunda sincronización: PATCH del lead, sin buscar de nuevo ni repetir la nota.
    antes = len(g.pedidos)
    assert pd.guardar({**LEAD, "crm_id": crm_id}) == crm_id
    assert [p.method + " " + p.url.path for p in g.pedidos[antes:]] == ["PATCH /api/v1/leads/uuid-lead"]


def test_pipedrive_reusa_persona_existente():
    g = Grabador({("GET", "/api/v2/persons/search"): {"data": {"items": [{"item": {"id": 8}}]}},
                  ("POST", "/api/v1/leads"): {"data": {"id": "L"}}, ("POST", "/api/v1/notes"): {"data": {}}})
    assert Pipedrive("t", http=g.http()).guardar(LEAD).startswith("8:L")
    assert not any(p.method == "POST" and p.url.path == "/api/v2/persons" for p in g.pedidos)
    assert g.pedidos[0].url.params["fields"] == "phone" and g.pedidos[0].url.params["exact_match"] == "true"


# ---------------------------------------------------------------------- Google Sheets
def test_sheets_planilla_vacia_escribe_encabezados_y_fila_en_raw():
    g = Grabador({("GET", "/values/"): {"range": "Leads!A1:A1"}, ("POST", ":append"): {"updates": {}}})
    Sheets("PLANILLA", "Leads", lambda: "tok-g", http=g.http()).guardar(LEAD)
    encabezados, fila = (json.loads(p.content)["values"][0] for p in g.pedidos[1:])
    assert encabezados[0] == "id" and fila[0] == 7 and fila[3] == "+5491158973378"
    assert all(p.url.params.get("valueInputOption", "RAW") == "RAW" for p in g.pedidos)
    assert g.pedidos[0].headers["Authorization"] == "Bearer tok-g"
    assert g.pedidos[0].url.path.endswith("/values/'Leads'!A:A")


def test_sheets_actualiza_la_fila_del_mismo_lead():
    g = Grabador({("GET", "/values/"): {"values": [["id"], ["3"], ["7"], ["9"]]}, ("PUT", "/values/"): {}})
    Sheets("P", "Leads", lambda: "t", http=g.http()).guardar(LEAD)
    assert g.pedidos[1].method == "PUT" and "A3:O3" in str(g.pedidos[1].url)


def test_sheets_neutraliza_formulas():
    fila = fila_sheets({**LEAD, "nombre": "=HYPERLINK(\"http://x\")", "motivo": "+5 puntos", "email": "@cmd"})
    assert fila[2].startswith("'=") and fila[9].startswith("'+") and fila[4] == "'@cmd"
    assert fila[3] == "+5491158973378"  # el teléfono no se toca


def test_sheets_sin_permiso_no_reintenta():
    g = Grabador({("GET", "/values/"): httpx.Response(403, json={"error": {"message": "The caller does not have permission"}})})
    with pytest.raises(ErrorCRM) as e:
        Sheets("P", "Leads", lambda: "t", http=g.http(), dormir=sin_dormir).guardar(LEAD)
    assert not e.value.reintentable and "permission" in str(e.value)


# ---------------------------------------------------------------------- IA
def test_anthropic_formato_y_reintento_529():
    veces = []

    def responder(pedido):
        veces.append(json.loads(pedido.content))
        if len(veces) == 1:
            return httpx.Response(529, json={"type": "error", "error": {"type": "overloaded_error"}})
        return {"content": [{"type": "text", "text": "{\"respuesta\": \"hola\"}"}], "stop_reason": "end_turn",
                "usage": {"input_tokens": 100, "output_tokens": 10}}

    g = Grabador({("POST", "/v1/messages"): responder})
    p = ProveedorAnthropic("clave", "modelo-x", http=g.http(), dormir=sin_dormir)
    r = p.responder("sistema", [{"role": "assistant", "content": "hola"}, {"role": "user", "content": "a"},
                                {"role": "user", "content": "b"}], 300)
    assert r.texto == "{\"respuesta\": \"hola\"}" and r.tokens_entrada == 100
    cuerpo = veces[1]
    assert cuerpo["system"] == "sistema" and cuerpo["messages"] == [{"role": "user", "content": "a\nb"}]
    assert g.pedidos[0].headers["x-api-key"] == "clave" and g.pedidos[0].headers["anthropic-version"] == "2023-06-01"


def test_openai_formato_y_error():
    g = Grabador({("POST", "/v1/chat/completions"): {"choices": [{"message": {"content": "ok"}}],
                                                      "usage": {"prompt_tokens": 5, "completion_tokens": 1}}})
    assert ProveedorOpenAI("k", "m", http=g.http()).responder("s", [{"role": "user", "content": "x"}], 50).texto == "ok"
    assert json.loads(g.pedidos[0].content)["messages"][0] == {"role": "system", "content": "s"}
    g = Grabador({("POST", "/v1/chat/completions"): httpx.Response(401, json={"error": "bad key"})})
    with pytest.raises(ErrorIA):
        ProveedorOpenAI("k", "m", http=g.http()).responder("s", [{"role": "user", "content": "x"}], 50)


def test_parsear_salida_de_la_ia():
    s = parsear_salida("Acá va:\n```json\n{\"respuesta\": \"¿Zona?\", \"datos\": {\"urgencia\": \"ALTA\", "
                       "\"presupuesto_moneda\": \"ars\", \"presupuesto_monto\": 150000}, \"derivar\": false}\n```")
    assert s.datos.urgencia == "alta" and s.datos.presupuesto_moneda == "ARS" and s.datos.presupuesto_monto == 150000
    for malo in ("sin json", "{\"respuesta\": \"\"}", "{\"respuesta\": \"x\", \"datos\": {\"urgencia\": \"ya\"}}",
                 "{\"respuesta\": \"x\", \"datos\": {\"presupuesto_monto\": -1}}", "{roto"):
        with pytest.raises(ErrorIA):
            parsear_salida(malo)


# ---------------------------------------------------------------------- WhatsApp
def test_whatsapp_plantilla_formato_oficial_y_131047():
    g = Grabador({("POST", "/messages"): {"messages": [{"id": "wamid.X"}]}})
    wa = ClienteWhatsApp("tok", "123", http=g.http(), dormir=sin_dormir)
    assert wa.enviar(Plantilla("549111", "primer_contacto_lead", "es_AR", ("Ana\nPérez", ""))) == "wamid.X"
    cuerpo = json.loads(g.pedidos[0].content)
    assert "/v27.0/123/messages" in str(g.pedidos[0].url)
    assert cuerpo["template"]["components"][0]["parameters"] == [{"type": "text", "text": "Ana Pérez"},
                                                                  {"type": "text", "text": "-"}]
    g = Grabador({("POST", "/messages"): httpx.Response(400, json={"error": {"code": 131047, "message": "Re-engagement"}})})
    with pytest.raises(ErrorWhatsApp) as e:
        ClienteWhatsApp("tok", "123", http=g.http()).enviar(Plantilla("549111", "x", "es_AR"))
    assert e.value.fuera_de_ventana


def test_leer_mensajes_ignora_estados_y_otros_campos():
    aviso = {"object": "whatsapp_business_account", "entry": [{"changes": [
        {"field": "messages", "value": {"statuses": [{"id": "x", "status": "read"}]}},
        {"field": "messages", "value": {"contacts": [{"wa_id": "549", "profile": {"name": "A"}}],
                                        "messages": [{"id": "m1", "from": "549", "type": "text", "text": {"body": "hola"},
                                                      "timestamp": "1764511200"},
                                                     {"id": "m2", "from": "549", "type": "button", "button": {"text": "Sí"}},
                                                     {"from": "549", "type": "text"}]}},
        {"field": "otra_cosa", "value": {"messages": [{"id": "m3", "from": "1"}]}}]}]}
    m = leer_mensajes(aviso)
    assert [(x.id, x.texto, x.nombre) for x in m] == [("m1", "hola", "A"), ("m2", "Sí", "A")]
    assert m[0].fecha == datetime(2025, 11, 30, 14, 0, tzinfo=timezone.utc)
    assert leer_mensajes("basura") == [] and leer_mensajes({"entry": [None]}) == []
    assert cuerpo_de(Plantilla("1", "p", "es_AR"))["template"] == {"name": "p", "language": {"code": "es_AR"}}


# ---------------------------------------------------------------------- firmas
def test_firma_meta():
    cuerpo = b'{"a": 1}'
    buena = "sha256=" + hmac.new(b"sec", cuerpo, hashlib.sha256).hexdigest()
    assert firmas.meta_valida(cuerpo, buena, "sec")
    assert not firmas.meta_valida(cuerpo + b" ", buena, "sec")
    assert not firmas.meta_valida(cuerpo, buena, "")  # sin secreto configurado se rechaza todo
    assert not firmas.meta_valida(cuerpo, None, "sec") and not firmas.meta_valida(cuerpo, "sha256=ñ", "sec")


def test_firma_typeform_es_base64():
    cuerpo = json.dumps(typeform()).encode()
    buena = "sha256=" + base64.b64encode(hmac.new(b"tf", cuerpo, hashlib.sha256).digest()).decode()
    assert firmas.typeform_valida(cuerpo, buena, "tf")
    hexa = "sha256=" + hmac.new(b"tf", cuerpo, hashlib.sha256).hexdigest()
    assert not firmas.typeform_valida(cuerpo, hexa, "tf")


def test_firma_formulario_con_hora():
    ahora = datetime(2026, 11, 30, 14, 0, tzinfo=timezone.utc)
    t = int(ahora.timestamp())
    cuerpo = b'{"telefono": "11 5897 3378"}'
    firma = firmas.firmar_formulario(cuerpo, "s", t)
    assert firmas.formulario_valida(cuerpo, firma, "s", ahora)
    assert not firmas.formulario_valida(cuerpo, firma, "otro", ahora)
    assert not firmas.formulario_valida(b'{"telefono": "1"}', firma, "s", ahora)
    assert not firmas.formulario_valida(cuerpo, firmas.firmar_formulario(cuerpo, "s", t - 301), "s", ahora)  # vieja
    for rara in ("", "t=abc,v1=x", "v1=solo", "t=99999999999999999999,v1=x", "basura"):
        assert not firmas.formulario_valida(cuerpo, rara, "s", ahora)


# ---------------------------------------------------------------------- fuentes
def test_typeform_por_ref_tipo_y_ocultos():
    lead = fuentes.desde_typeform(typeform(hidden={"utm_source": "google", "zona": "Olivos"}))
    assert (lead.id_externo, lead.nombre, lead.telefono, lead.email) == ("ev1", "Juan Gómez", "5491122334455", "juan@mail.com")
    assert lead.campos == {"necesidad": "Reparación", "zona": "Olivos"}
    assert "utm_source=google" in lead.fuente_detalle


def test_typeform_campos_extra_y_eventos_ajenos():
    respuestas = [{"type": "text", "text": "Tigre", "field": {"ref": "donde_es_la_obra"}},
                  {"type": "text", "text": "11 2233 4455", "field": {"ref": "tu_cel"}}]
    extra = fuentes.campos_extra("donde_es_la_obra=zona, Tu Cel=telefono")
    lead = fuentes.desde_typeform(typeform(answers=respuestas), extra)
    assert lead.campos["zona"] == "Tigre" and lead.telefono == "5491122334455"
    assert fuentes.desde_typeform({"event_type": "otro"}) is None and fuentes.desde_typeform([]) is None


def test_meta_lead_ads():
    avisos = fuentes.avisos_leadgen(json.loads(b'{"object": "page", "entry": [{"changes": [{"field": "leadgen", '
                                               b'"value": {"leadgen_id": 444, "form_id": 1}}, {"field": "feed"}]}]}'))
    assert avisos == [{"leadgen_id": "444", "form_id": "1", "page_id": "", "ad_id": ""}]
    lead = fuentes.desde_meta({"field_data": [{"name": "full_name", "values": ["Carla Ruiz"]},
                                              {"name": "phone_number", "values": ["+5491166667777"]},
                                              {"name": "email", "values": ["carla@mail.com"]},
                                              {"name": "¿Qué necesitás?", "values": ["mantenimiento"]}]}, avisos[0])
    assert (lead.nombre, lead.telefono, lead.email) == ("Carla Ruiz", "5491166667777", "carla@mail.com")
    assert lead.campos == {"necesidad": "mantenimiento"} and lead.consentimiento
    assert fuentes.avisos_leadgen({"object": "whatsapp_business_account"}) == []


def test_lector_meta_graph_api():
    g = Grabador({("GET", "/v27.0/444"): {"id": "444", "field_data": []}})
    lector = fuentes.LectorMeta("tok", http=g.http(), dormir=sin_dormir)
    assert lector.obtener("444")["id"] == "444"
    assert g.pedidos[0].headers["Authorization"] == "Bearer tok" and "tok" not in str(g.pedidos[0].url)
    with pytest.raises(fuentes.ErrorMeta):
        lector.obtener("../me")  # el id se valida: no se arma una URL con lo que venga
    with pytest.raises(fuentes.ErrorMeta):
        fuentes.LectorMeta("", http=g.http()).obtener("444")


def test_formulario_datos_invalidos_quedan_como_problemas():
    datos = fuentes.FormularioIn(telefono="123", email="no-es-mail", nombre="  Ana  ")
    lead = fuentes.desde_formulario(datos, b"x")
    assert lead.telefono is None and lead.email is None and len(lead.problemas) == 2 and lead.nombre == "Ana"
