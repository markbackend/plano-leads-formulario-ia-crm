"""Bugs encontrados en la tercera vuelta (revisión independiente antes de publicar), cada uno con su prueba.

Cada prueba se escribió ANTES del arreglo y fallaba con el código anterior.
"""

import json
from pathlib import Path

import httpx
import pytest
from conftest import ANA, CLAVE, SECRETO_FORM, VENDEDOR, Charla, firmar_meta, lead_form

from leads import firmas
from leads.config import RAIZ
from leads.crm import Pipedrive
from leads.ia import ProveedorFalso
from leads.negocio import cargar
from leads.normalizar import DatoInvalido, telefono_ar
from leads.servicios import armar
from leads.whatsapp import ErrorWhatsApp, Plantilla

BEARER = {"Authorization": f"Bearer {CLAVE}"}


def _post_form(http, s, cuerpo: bytes):
    firma = firmas.firmar_formulario(cuerpo, SECRETO_FORM, int(s.reloj().timestamp()))
    return http.post("/webhooks/formulario", content=cuerpo,
                     headers={"X-Firma": firma, "Content-Type": "application/json"})


# 1. Teléfono sin código de área ----------------------------------------------------------------------------
@pytest.mark.parametrize("texto", ["15 5897-3378", "155897-3378", "1 5897 3378 0"])
def test_celular_sin_codigo_de_area_se_rechaza(texto):
    """Antes: '15 5897-3378' se guardaba como 5491558973378 (el 15 tomado como código de área): número inventado,
    WhatsApp fallaba y el lead quedaba 'sin_whatsapp' sin que nadie le pidiera el número bien."""
    with pytest.raises(DatoInvalido):
        telefono_ar(texto)


def test_numeros_validos_siguen_andando():
    assert telefono_ar("11 15 5897-3378") == "5491158973378"
    assert telefono_ar("0351 15 512-3456") == "5493515123456"
    assert telefono_ar("+54 9 2944 12-3456") == "5492944123456"


# 2. "baja" dentro de una frase normal ----------------------------------------------------------------------
@pytest.mark.parametrize("texto", ["El aire no enfría, la temperatura no baja", "Es un departamento en planta baja",
                                   "la presión baja cuando lo prendo"])
def test_la_palabra_baja_en_una_frase_no_corta_el_bot(s, wa, ana, texto):
    """Antes: cualquier mensaje con la palabra 'baja' daba de baja al lead (un cliente de aires que dice
    'no baja la temperatura' no recibía más mensajes)."""
    s.embudo.recibir(lead_form(), s.reloj())
    ana(texto)
    lead = s.almacen.lead(1)
    assert lead["estado"] != "baja" and not lead["bot_pausado"]


@pytest.mark.parametrize("texto", ["baja", "BAJA", "Quiero la baja", "dame de baja", "stop", "no me escriban más",
                                   "Por favor no me escriban mas", "dejen de escribirme"])
def test_los_pedidos_de_baja_reales_siguen_funcionando(s, ana, texto):
    s.embudo.recibir(lead_form(), s.reloj())
    ana(texto)
    assert s.almacen.lead(1)["estado"] == "baja"


# 3. Meta manda varios leads en un aviso y uno falla ---------------------------------------------------------
def test_si_falla_un_lead_del_aviso_de_meta_no_se_pierden_los_otros(http, s, lector):
    """Antes: con dos leads en el mismo aviso, si el segundo no se podía leer se respondía 503 pero el primero
    ya estaba marcado como procesado y su tarea no corría (FastAPI no ejecuta tareas si hay error): al reintentar
    Meta, el primero se descartaba como repetido y se perdía."""
    lector.leads["111"] = {"field_data": [{"name": "full_name", "values": ["Uno"]},
                                          {"name": "phone_number", "values": ["+5491111111111"]}]}
    cambio = lambda i: {"field": "leadgen", "value": {"leadgen_id": i, "page_id": "P", "form_id": "F"}}  # noqa: E731
    cuerpo = json.dumps({"object": "page", "entry": [{"id": "P", "changes": [cambio("111"), cambio("222")]}]}).encode()
    cabecera = {"X-Hub-Signature-256": firmar_meta(cuerpo)}
    assert http.post("/webhooks/meta", content=cuerpo, headers=cabecera).status_code == 503
    lector.leads["222"] = {"field_data": [{"name": "full_name", "values": ["Dos"]},
                                          {"name": "phone_number", "values": ["+5491122222222"]}]}
    assert http.post("/webhooks/meta", content=cuerpo, headers=cabecera).json()["leads"] == 2
    assert s.almacen.contar_por()["total"] == 2


# 4 y 5. Lead derivado a una persona -------------------------------------------------------------------------
def test_reanudar_bot_de_un_lead_derivado_vuelve_a_contestar(http, s, wa, ana):
    """Antes: 'Reanudar bot' ponía bot_pausado=0 pero el estado seguía 'derivado' y el bot no contestaba nunca."""
    s.embudo.recibir(lead_form(), s.reloj())
    ana("quiero hablar con una persona")
    assert s.almacen.lead(1)["estado"] == "derivado"
    r = http.post("/admin/api/leads/1/acciones", json={"accion": "reanudar_bot"}, headers=BEARER)
    assert r.json()["estado"] == "calificando" and r.json()["bot_pausado"] is False
    assert ana("necesito una instalación") != []


def test_aviso_al_vendedor_de_un_lead_derivado_se_reintenta(s, wa, ana):
    """Antes: si fallaba el aviso de un lead que pidió una persona, nunca se reintentaba (la tarea solo
    buscaba leads 'calificados' calientes)."""
    s.embudo.recibir(lead_form(), s.reloj())
    wa.fallar = ErrorWhatsApp("caído", 503)
    ana("quiero hablar con una persona")
    wa.fallar = None
    assert s.embudo.tareas(s.reloj())["avisos_vendedor"] == 1
    avisos = [x for x in wa.para(VENDEDOR) if isinstance(x, Plantilla)]
    assert len(avisos) == 1
    assert s.embudo.tareas(s.reloj())["avisos_vendedor"] == 0


# 6. Pipedrive: error a mitad de camino -------------------------------------------------------------------------
def test_pipedrive_no_duplica_el_lead_si_falla_la_nota(config, wa, reloj):
    """Antes: persona y lead se creaban, la nota fallaba, el id no se guardaba y en el reintento se creaba
    OTRO lead en Pipedrive (y otra persona si la búsqueda todavía no la veía)."""
    pedidos, nota_falla = [], [True]

    def responder(p: httpx.Request):
        pedidos.append((p.method, p.url.path))
        if p.url.path.endswith("/persons/search"):
            return httpx.Response(200, json={"success": True, "data": {"items": []}})
        if p.url.path.endswith("/persons"):
            return httpx.Response(201, json={"success": True, "data": {"id": 7}})
        if p.url.path.endswith("/leads"):
            return httpx.Response(201, json={"success": True, "data": {"id": "uuid-lead"}})
        if p.url.path.endswith("/notes"):
            if nota_falla[0]:
                return httpx.Response(503, json={"success": False, "error": "caído"})
            return httpx.Response(201, json={"success": True, "data": {"id": 1}})
        return httpx.Response(200, json={"success": True, "data": {}})

    pd = Pipedrive("t", http=httpx.Client(transport=httpx.MockTransport(responder)), dormir=lambda _: None)
    s = armar(config, whatsapp=wa, crm=pd, reloj=reloj)
    s.embudo.recibir(lead_form(necesidad="instalación", zona="Olivos", urgencia="urgente", presupuesto="700000"),
                     s.reloj())
    assert s.embudo.sincronizar_crm(s.reloj()) == (0, 1)
    nota_falla[0] = False
    reloj.avanzar(hours=1)
    assert s.embudo.sincronizar_crm(s.reloj()) == (1, 0)
    assert [m for m, ruta in pedidos if ruta.endswith("/leads")].count("POST") == 1
    assert [m for m, ruta in pedidos if ruta.endswith("/persons")].count("POST") == 1
    assert s.almacen.lead(1)["crm_id"] == "7:uuid-lead:1"


# 7. IA caída y el lead pide una persona ----------------------------------------------------------------------
def test_con_la_ia_caida_igual_se_deriva_a_una_persona(config, wa, reloj):
    """Antes: si la IA fallaba, las preguntas fijas ignoraban 'quiero hablar con una persona' y seguían
    preguntando (el README promete que eso pausa el bot y avisa al vendedor)."""
    negocio = cargar(RAIZ / "negocio.json")
    s = armar(config, whatsapp=wa, proveedor_ia=ProveedorFalso(negocio, falla=True), reloj=reloj, sin_crm=True)
    s.embudo.recibir(lead_form(), s.reloj())
    Charla(s)("Prefiero hablar con una persona, gracias")
    assert s.almacen.lead(1)["estado"] == "derivado"
    assert any(isinstance(x, Plantilla) for x in wa.para(VENDEDOR))


# 8. Formulario JSON con tipos que mandan los plugins -----------------------------------------------------------
def test_formulario_con_telefono_numerico_y_consentimiento_si(http, s):
    """Antes: 422 si el sitio mandaba el teléfono como número o el consentimiento como "si"/"on" (lo común en
    plugins de WordPress y en n8n): el lead se perdía."""
    cuerpo = json.dumps({"id": "wp-1", "nombre": "Ana", "telefono": 1158973378, "consentimiento": "si",
                         "presupuesto": 350000.0}).encode()
    r = _post_form(http, s, cuerpo)
    assert r.status_code == 202, r.text
    lead = s.almacen.lead(1)
    assert lead["telefono"] == ANA and lead["consentimiento"] == 1


# 9. Formulario sin id que vuelve a llegar días después --------------------------------------------------------
def test_formulario_sin_id_repetido_dias_despues_no_se_descarta(http, s, wa, reloj):
    """Antes: sin 'id', el id del evento era el hash del cuerpo: la misma persona que volvía a llenar el
    formulario igual (otro día) quedaba descartada para siempre como 'reintento' y no se la recontactaba."""
    cuerpo = json.dumps({"nombre": "Ana", "telefono": "11 5897-3378"}).encode()
    assert _post_form(http, s, cuerpo).json()["duplicado"] is False
    assert _post_form(http, s, cuerpo).json()["duplicado"] is True  # reenvío inmediato: sí es duplicado
    for horas in (24, 48, 24):
        reloj.avanzar(hours=horas)
        s.embudo.tareas(s.reloj())
    assert s.almacen.lead(1)["estado"] == "sin_respuesta"
    reloj.avanzar(days=10)
    assert _post_form(http, s, cuerpo).json()["duplicado"] is False
    assert s.almacen.lead(1)["estado"] == "contactado"


# 10. Despliegue detrás del proxy de un PaaS --------------------------------------------------------------------
def test_procfile_confia_en_la_ip_que_manda_el_proxy():
    """Antes: '--proxy-headers' solo confía en 127.0.0.1; en Railway/Render el proxy tiene otra IP, así que todos
    los envíos del formulario público parecían venir de la misma IP y el tope (10 por hora) frenaba a todos."""
    procfile = (Path(RAIZ) / "Procfile").read_text(encoding="utf-8")
    assert "--proxy-headers" in procfile and "--forwarded-allow-ips" in procfile
