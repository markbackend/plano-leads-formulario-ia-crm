"""Endpoints: webhooks firmados, dedupe, formulario público, tablero y API con clave, seguridad."""

import base64
import hashlib
import hmac
import json

from conftest import (ANA, CLAVE, SECRETO_FORM, SECRETO_TYPEFORM, VERIFICAR, aviso_leadgen, aviso_whatsapp,
                      firmar_meta, typeform)
from fastapi.testclient import TestClient

from leads import firmas
from leads.app import Limitador, crear_app
from leads.servicios import armar

BEARER = {"Authorization": f"Bearer {CLAVE}"}
BASIC = {"Authorization": "Basic " + base64.b64encode(f"admin:{CLAVE}".encode()).decode()}


def enviar_form(http, s, datos: dict, secreto=SECRETO_FORM, desfase=0):
    cuerpo = json.dumps(datos).encode()
    firma = firmas.firmar_formulario(cuerpo, secreto, int(s.reloj().timestamp()) + desfase)
    return http.post("/webhooks/formulario", content=cuerpo, headers={"X-Firma": firma, "Content-Type": "application/json"})


def test_salud(http):
    r = http.get("/salud")
    assert r.status_code == 200 and r.json()["estado"] == "ok" and r.headers["X-Content-Type-Options"] == "nosniff"


def test_formulario_firmado_crea_lead_y_escribe(http, s, wa):
    r = enviar_form(http, s, {"id": "wp-1", "nombre": "Ana Pérez", "telefono": "011 15 5897-3378", "servicio": "Instalación",
                              "consentimiento": True, "origen": "landing-verano", "campo_raro": "se ignora"})
    assert r.status_code == 202 and r.json()["duplicado"] is False
    lead = s.almacen.lead(1)
    assert lead["telefono"] == ANA and lead["fuente_detalle"] == "landing-verano" and lead["estado"] == "contactado"
    assert len(wa.para(ANA)) == 1
    # El sitio reintenta el mismo envío: no se duplica.
    assert enviar_form(http, s, {"id": "wp-1", "telefono": "1158973378"}).json()["duplicado"] is True
    assert s.almacen.contar_por()["total"] == 1


def test_formulario_firma_mala_vieja_o_sin_secreto(http, s, config):
    datos = {"telefono": "1158973378"}
    assert enviar_form(http, s, datos, secreto="otro").status_code == 401
    assert enviar_form(http, s, datos, desfase=-600).status_code == 401  # reenvío de un pedido viejo
    assert http.post("/webhooks/formulario", json=datos).status_code == 401
    config.formulario_secreto = ""
    assert enviar_form(http, s, datos, secreto="").status_code == 401
    assert s.almacen.contar_por()["total"] == 0


def test_formulario_sin_contacto_o_invalido_da_422(http, s):
    r = enviar_form(http, s, {"nombre": "Sin datos", "telefono": "123"})
    assert r.status_code == 422 and "teléfono" in r.json()["detail"]
    assert enviar_form(http, s, {"telefono": ["no", "es", "texto"]}).status_code == 422
    cuerpo = b"no es json"
    firma = firmas.firmar_formulario(cuerpo, SECRETO_FORM, int(s.reloj().timestamp()))
    assert http.post("/webhooks/formulario", content=cuerpo, headers={"X-Firma": firma}).status_code == 422


def test_cuerpo_demasiado_grande(http):
    r = http.post("/webhooks/meta", content=b"x" * 1_000_001, headers={"X-Hub-Signature-256": "sha256=x"})
    assert r.status_code == 413


def test_typeform(http, s, wa):
    cuerpo = json.dumps(typeform()).encode()
    firma = "sha256=" + base64.b64encode(hmac.new(SECRETO_TYPEFORM.encode(), cuerpo, hashlib.sha256).digest()).decode()
    r = http.post("/webhooks/typeform", content=cuerpo, headers={"Typeform-Signature": firma})
    assert r.status_code == 200 and r.json()["duplicado"] is False
    assert http.post("/webhooks/typeform", content=cuerpo, headers={"Typeform-Signature": firma}).json()["duplicado"]
    lead = s.almacen.lead(1)
    assert lead["fuente"] == "typeform" and lead["email"] == "juan@mail.com" and lead["telefono"] == "5491122334455"
    assert http.post("/webhooks/typeform", content=cuerpo, headers={"Typeform-Signature": "sha256=malo"}).status_code == 401


def test_typeform_sin_contacto_responde_2xx_para_no_desactivar_el_webhook(http, s):
    cuerpo = json.dumps(typeform(answers=[{"type": "text", "text": "x", "field": {"ref": "otra"}}])).encode()
    firma = "sha256=" + base64.b64encode(hmac.new(SECRETO_TYPEFORM.encode(), cuerpo, hashlib.sha256).digest()).decode()
    r = http.post("/webhooks/typeform", content=cuerpo, headers={"Typeform-Signature": firma})
    assert r.status_code == 200 and r.json()["ok"] is False


def test_verificacion_del_webhook_de_meta(http):
    r = http.get("/webhooks/meta", params={"hub.mode": "subscribe", "hub.verify_token": VERIFICAR, "hub.challenge": "123"})
    assert r.status_code == 200 and r.text == "123"
    assert http.get("/webhooks/meta", params={"hub.mode": "subscribe", "hub.verify_token": "x",
                                              "hub.challenge": "1"}).status_code == 403


def test_meta_lead_ads(http, s, lector, wa):
    lector.leads["444555666"] = {"id": "444555666", "field_data": [
        {"name": "full_name", "values": ["Carla Ruiz"]}, {"name": "phone_number", "values": ["+54 9 11 6666-7777"]}]}
    cuerpo = aviso_leadgen()
    r = http.post("/webhooks/meta", content=cuerpo, headers={"X-Hub-Signature-256": firmar_meta(cuerpo)})
    assert r.status_code == 200 and r.json()["leads"] == 1
    lead = s.almacen.lead(1)
    assert lead["fuente"] == "meta" and lead["telefono"] == "5491166667777" and lead["consentimiento"] == 1
    # Meta reintenta el mismo aviso: no se duplica.
    assert http.post("/webhooks/meta", content=cuerpo, headers={"X-Hub-Signature-256": firmar_meta(cuerpo)}).json()["leads"] == 0
    assert len(wa.para("5491166667777")) == 1


def test_meta_lead_ads_si_no_se_puede_leer_pide_reintento(http, s, lector):
    cuerpo = aviso_leadgen("777")
    cabecera = {"X-Hub-Signature-256": firmar_meta(cuerpo)}
    assert http.post("/webhooks/meta", content=cuerpo, headers=cabecera).status_code == 503
    lector.leads["777"] = {"field_data": [{"name": "email", "values": ["x@y.com"]}]}
    r = http.post("/webhooks/meta", content=cuerpo, headers=cabecera)  # el reintento de Meta ahora funciona
    assert r.status_code == 200 and r.json()["leads"] == 1 and s.almacen.lead(1)["estado"] == "sin_whatsapp"


def test_mensaje_de_whatsapp_por_webhook(http, s, wa):
    cuerpo = aviso_whatsapp([{"from": ANA, "id": "wamid.1", "timestamp": "1764511200", "type": "text",
                              "text": {"body": "Hola, necesito un service en Olivos"}}])
    r = http.post("/webhooks/meta", content=cuerpo, headers={"X-Hub-Signature-256": firmar_meta(cuerpo)})
    assert r.status_code == 200 and r.json()["mensajes"] == 1
    assert "cuándo" in wa.para(ANA)[-1].texto
    assert http.post("/webhooks/meta", content=cuerpo, headers={"X-Hub-Signature-256": "sha256=00"}).status_code == 401


def test_formulario_publico(http, s, wa):
    assert "Acepto" in http.get("/formulario").text
    datos = {"nombre": "<b>Ana</b>", "telefono": "11 5897-3378", "servicio": "reparación", "zona": "CABA",
             "consentimiento": "si"}
    r = http.post("/formulario", data=datos)
    assert r.status_code == 200 and "Gracias" in r.text and r.headers["X-Frame-Options"] == "DENY"
    assert s.almacen.lead(1)["consentimiento"] == 1 and len(wa.para(ANA)) == 1


def test_formulario_publico_trampa_consentimiento_y_telefono(http, s):
    base = {"nombre": "Bot", "telefono": "1158973378", "consentimiento": "si"}
    assert http.post("/formulario", data={**base, "sitio_web": "spam.com"}).status_code == 200
    assert s.almacen.contar_por()["total"] == 0  # el bot cree que funcionó, pero no se guarda
    assert http.post("/formulario", data={**base, "consentimiento": ""}).status_code == 422
    r = http.post("/formulario", data={**base, "telefono": "12"})
    assert r.status_code == 422 and "teléfono" in r.text


def test_formulario_publico_limite_por_ip(config, wa, crm, reloj):
    config.max_formularios_ip_hora = 2
    with TestClient(crear_app(armar(config, whatsapp=wa, crm=crm, reloj=reloj), iniciar_tareas=False)) as http:
        codigos = [http.post("/formulario", data={"nombre": "x", "telefono": f"11 5897 33{i:02d}",
                                                  "consentimiento": "si"}).status_code for i in range(3)]
    assert codigos == [200, 200, 429]


def test_limitador_libera_con_el_tiempo():
    lim = Limitador(1, ventana=10)
    assert lim.permitir("ip", 0) and not lim.permitir("ip", 5) and lim.permitir("ip", 11)


def test_api_pide_bearer(http, s):
    s.embudo.recibir(__import__("conftest").lead_form(), s.reloj())
    assert http.get("/admin/api/leads").status_code == 401
    assert http.get("/admin/api/leads", headers={"Authorization": "Bearer mala"}).status_code == 401
    assert http.get("/admin/api/leads", headers=BASIC).status_code == 401  # la API no acepta Basic
    r = http.get("/admin/api/leads", headers=BEARER)
    assert r.status_code == 200 and r.json()["leads"][0]["telefono"] == ANA
    assert http.get("/admin/api/leads/1", headers=BEARER).json()["mensajes"][0]["direccion"] == "saliente"
    assert http.get("/admin/api/leads/99", headers=BEARER).status_code == 404
    assert http.get("/admin/api/leads?estado=hackeado", headers=BEARER).status_code == 422
    assert http.get("/admin/api/leads?limite=5000", headers=BEARER).status_code == 422
    assert http.get("/admin/api/resumen", headers=BEARER).json()["total"] == 1


def test_api_paginacion_y_busqueda_con_comodines(http, s):
    from conftest import lead_form
    for i in range(5):
        s.embudo.recibir(lead_form(telefono=f"54911580000{i:02d}", nombre=f"Lead {i}", id_externo=str(i)), s.reloj())
    s.embudo.recibir(lead_form(telefono="5491158000099", nombre="100% real_", id_externo="x"), s.reloj())
    pagina = http.get("/admin/api/leads?limite=2", headers=BEARER).json()
    assert [x["id"] for x in pagina["leads"]] == [6, 5] and pagina["siguiente_desde_id"] == 5
    siguiente = http.get(f"/admin/api/leads?limite=2&desde_id={pagina['siguiente_desde_id']}", headers=BEARER).json()
    assert [x["id"] for x in siguiente["leads"]] == [4, 3]
    assert [x["id"] for x in http.get("/admin/api/leads?buscar=%25", headers=BEARER).json()["leads"]] == [6]


def test_api_acciones(http, s):
    from conftest import lead_form
    s.embudo.recibir(lead_form(), s.reloj())
    r = http.post("/admin/api/leads/1/acciones", json={"accion": "pausar_bot"}, headers=BEARER)
    assert r.json()["bot_pausado"] is True
    assert http.post("/admin/api/leads/1/acciones", json={"accion": "borrar_todo"}, headers=BEARER).status_code == 422
    http.post("/admin/api/leads/1/acciones", json={"accion": "marcar_baja"}, headers=BEARER)
    assert http.post("/admin/api/leads/1/acciones", json={"accion": "reanudar_bot"}, headers=BEARER).status_code == 409
    assert http.post("/admin/api/tareas", headers=BEARER).json()["crm_ok"] == 1


def test_tablero_html_basic_y_escapa(http, s):
    from conftest import lead_form
    s.embudo.recibir(lead_form(nombre="<script>alert(1)</script>"), s.reloj())
    assert http.get("/admin/leads").status_code == 401
    r = http.get("/admin/leads", headers=BASIC)
    assert r.status_code == 200 and "<script>alert" not in r.text and "&lt;script&gt;" in r.text
    assert "default-src 'none'" in r.headers["Content-Security-Policy"]
    detalle = http.get("/admin/leads/1", headers=BASIC)
    assert detalle.status_code == 200 and "primer_contacto_lead" in detalle.text
    assert http.get("/admin/leads?estado=<x>", headers=BASIC).status_code == 200  # filtro inválido se ignora


def test_tablero_acciones_con_csrf(http, s):
    from conftest import lead_form
    s.embudo.recibir(lead_form(), s.reloj())
    assert http.post("/admin/leads/1/acciones", data={"accion": "pausar_bot", "csrf": "x"}, headers=BASIC).status_code == 403
    pagina = http.get("/admin/leads/1", headers=BASIC).text
    csrf = pagina.split("name='csrf' value='")[1].split("'")[0]
    r = http.post("/admin/leads/1/acciones", data={"accion": "pausar_bot", "csrf": csrf}, headers=BASIC,
                  follow_redirects=False)
    assert r.status_code == 303 and s.almacen.lead(1)["bot_pausado"] == 1
    assert http.post("/admin/leads/1/acciones", data={"accion": "otra", "csrf": csrf}, headers=BASIC).status_code == 422


def test_tablero_deshabilitado_sin_clave(config, wa, crm, reloj):
    config.admin_clave = ""
    with TestClient(crear_app(armar(config, whatsapp=wa, crm=crm, reloj=reloj), iniciar_tareas=False)) as http:
        assert http.get("/admin/api/leads", headers={"Authorization": "Bearer "}).status_code == 503


def test_modo_demo_solo_si_esta_activado(http, config, wa, crm, reloj):
    assert http.post("/demo/whatsapp", json={"texto": "hola"}).status_code == 404
    config.modo_demo = True
    with TestClient(crear_app(armar(config, whatsapp=wa, crm=crm, reloj=reloj), iniciar_tareas=False)) as demo:
        r = demo.post("/demo/whatsapp", json={"telefono": "5491100000001", "texto": "Necesito instalar un aire"})
        assert r.status_code == 200 and "barrio" in r.json()["respuestas"][0]


def test_error_interno_no_muestra_detalles(http, s):
    def romper(*_a, **_k):
        raise RuntimeError("detalle secreto de la base")

    s.almacen.contar_por = romper
    r = http.get("/admin/api/resumen", headers=BEARER)
    assert r.status_code == 500 and "secreto" not in r.text and r.json()["pedido"]
