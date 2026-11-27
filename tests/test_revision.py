"""Bugs encontrados en la segunda vuelta (revisión del código), cada uno con su prueba."""

import base64
import json

import httpx
from conftest import ANA, CLAVE, Charla, aviso_whatsapp, firmar_meta, lead_form

from leads.crm import HubSpot, fila_sheets
from leads.whatsapp import Entrante, leer_estados

BEARER = {"Authorization": f"Bearer {CLAVE}"}


def test_wa_id_extranjero_no_se_confunde_con_un_numero_argentino(s):
    """Antes: el wa_id británico 441512345678 (12 dígitos con '15' en el medio) se 'normalizaba' a 549..."""
    Charla(s, "441512345678")("hello, I need an installation")
    assert s.almacen.lead_por_telefono("441512345678") is not None
    assert s.almacen.contar_por()["total"] == 1


def test_wa_id_argentino_coincide_con_el_lead_del_formulario(s):
    s.embudo.recibir(lead_form(), s.reloj())
    s.embudo.mensaje(Entrante("wamid.x", "5491158973378", "necesito un service"), s.reloj())
    assert s.almacen.contar_por()["total"] == 1 and s.almacen.lead(1)["mensajes_lead"] == 1


def test_lead_sin_respuesta_que_vuelve_a_pedir_info_se_recontacta(s, wa, reloj):
    """Antes: se fusionaba en silencio y nunca más se le escribía."""
    s.embudo.recibir(lead_form(), s.reloj())
    for horas in (24, 48, 24):
        reloj.avanzar(hours=horas)
        s.embudo.tareas(s.reloj())
    assert s.almacen.lead(1)["estado"] == "sin_respuesta" and len(wa.para(ANA)) == 3
    reloj.avanzar(days=20)
    r = s.embudo.recibir(lead_form(id_externo="otra-vez"), s.reloj())
    assert r["estado"] == "contactado" and len(wa.para(ANA)) == 4
    lead = s.almacen.lead(1)
    assert lead["seguimientos"] == 0 and lead["veces_recibido"] == 2
    # Y los seguimientos se cuentan desde este nuevo contacto, no desde que llegó la primera vez.
    assert s.embudo.tareas(s.reloj())["seguimientos"] == 0
    reloj.avanzar(hours=24)
    assert s.embudo.tareas(s.reloj())["seguimientos"] == 1


def test_baja_no_se_recontacta_aunque_vuelva_por_formulario(s, wa, ana):
    s.embudo.recibir(lead_form(), s.reloj())
    ana("baja")
    s.embudo.recibir(lead_form(id_externo="otra"), s.reloj())
    assert s.almacen.lead(1)["estado"] == "baja" and len([x for x in wa.para(ANA)]) == 2


def test_seguimiento_cuenta_desde_el_primer_contacto_si_fallo_el_envio(s, wa, reloj):
    """Antes: si el primer mensaje salía horas después (WhatsApp caído), el seguimiento salía enseguida."""
    from leads.whatsapp import ErrorWhatsApp
    wa.fallar = ErrorWhatsApp("caído", 503)
    s.embudo.recibir(lead_form(), s.reloj())
    reloj.avanzar(hours=23)
    wa.fallar = None
    assert s.embudo.tareas(s.reloj())["contactados"] == 1
    reloj.avanzar(hours=2)
    assert s.embudo.tareas(s.reloj())["seguimientos"] == 0


def test_estado_failed_de_meta_marca_el_lead_sin_whatsapp(http, s, wa):
    """Antes: si Meta aceptaba el envío (200) y después avisaba 'failed', el lead quedaba esperando respuesta."""
    s.embudo.recibir(lead_form(), s.reloj())
    wamid = wa.enviados[0][0]
    aviso = json.dumps({"object": "whatsapp_business_account", "entry": [{"changes": [{"field": "messages", "value": {
        "statuses": [{"id": wamid, "status": "failed", "recipient_id": ANA, "timestamp": "1",
                      "errors": [{"code": 131026, "title": "Message undeliverable"}]}]}}]}]}).encode()
    r = http.post("/webhooks/meta", content=aviso, headers={"X-Hub-Signature-256": firmar_meta(aviso)})
    assert r.status_code == 200 and s.almacen.lead(1)["estado"] == "sin_whatsapp"
    assert leer_estados({"entry": [{"changes": [{"value": {"statuses": [{"id": "x", "status": "read"},
                                                                         {"status": "failed"}]}}]}]})[0].estado == "read"


def test_estado_failed_temporal_no_cambia_el_lead(s, wa):
    from leads.whatsapp import Estado
    s.embudo.recibir(lead_form(), s.reloj())
    s.embudo.estado_envio(Estado(wa.enviados[0][0], "failed", ANA, 131000), s.reloj())
    s.embudo.estado_envio(Estado("wamid.desconocido", "failed", ANA, 131026), s.reloj())
    assert s.almacen.lead(1)["estado"] == "contactado"


def test_dos_apps_de_meta_con_secretos_distintos(http, s, config):
    config.meta_app_secret = "secreto-whatsapp, secreto-leads"
    cuerpo = aviso_whatsapp([{"from": ANA, "id": "wamid.9", "type": "text", "text": {"body": "hola"}}])
    for secreto in ("secreto-whatsapp", "secreto-leads"):
        assert http.post("/webhooks/meta", content=cuerpo,
                         headers={"X-Hub-Signature-256": firmar_meta(cuerpo, secreto)}).status_code == 200
    assert http.post("/webhooks/meta", content=cuerpo,
                     headers={"X-Hub-Signature-256": firmar_meta(cuerpo, "otro")}).status_code == 401


def test_hubspot_no_borra_el_nombre_si_el_lead_no_lo_tiene():
    pedidos = []

    def responder(p):
        pedidos.append(json.loads(p.content))
        return httpx.Response(200, json={"id": "1"})

    hs = HubSpot("t", http=httpx.Client(transport=httpx.MockTransport(responder)))
    hs.guardar({"id": 1, "nombre": "", "telefono": ANA, "email": None, "estado": "nuevo", "crm_id": "1"})
    hs.guardar({"id": 1, "nombre": "Ana", "telefono": ANA, "email": None, "estado": "nuevo", "crm_id": "1"})
    assert "firstname" not in pedidos[0]["properties"] and "lastname" not in pedidos[0]["properties"]
    assert pedidos[1]["properties"]["firstname"] == "Ana" and "lastname" not in pedidos[1]["properties"]


def test_plantilla_sin_nombre_no_dice_hola_hola(s, wa):
    s.embudo.recibir(lead_form(nombre=""), s.reloj())
    assert wa.enviados[0][1].parametros[0] == "qué tal"


def test_acentos_y_mayusculas_en_zona_y_servicio(s):
    s.embudo.recibir(lead_form(necesidad="INSTALACION", zona="vicente lopez", urgencia="URGENTE", presupuesto="$ 650.000"),
                     s.reloj())
    lead = s.almacen.lead(1)
    assert lead["temperatura"] == "caliente" and "zona Vicente López" in lead["motivo"]


def test_tablero_muestra_horas_en_hora_argentina(http, s):
    s.embudo.recibir(lead_form(), s.reloj())  # 14:00 UTC
    basic = {"Authorization": "Basic " + base64.b64encode(f"x:{CLAVE}".encode()).decode()}
    assert "30/11 11:00" in http.get("/admin/leads", headers=basic).text


def test_fila_de_sheets_con_datos_como_texto_json():
    fila = fila_sheets({"id": 1, "datos": json.dumps({"zona": "CABA", "presupuesto_texto": "no sabe"}), "telefono": None})
    assert fila[11] == "CABA" and fila[13] == "no sabe" and fila[3] == ""
