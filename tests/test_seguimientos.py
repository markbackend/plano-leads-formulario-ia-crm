"""Seguimientos automáticos con tope, horario de envío y ventana de 24 h; cola del CRM."""

import threading

from conftest import ANA, lead_form

from leads.crm import ErrorCRM
from leads.whatsapp import Plantilla, Texto


def test_seguimientos_con_plantilla_y_tope(s, wa, reloj):
    s.embudo.recibir(lead_form(), s.reloj())
    reloj.avanzar(hours=23)
    assert s.embudo.tareas(s.reloj())["seguimientos"] == 0
    reloj.avanzar(hours=1)  # 24 h: primer seguimiento (11:00 local)
    assert s.embudo.tareas(s.reloj())["seguimientos"] == 1
    assert s.embudo.tareas(s.reloj())["seguimientos"] == 0  # no se repite
    ultimo = wa.para(ANA)[-1]
    assert isinstance(ultimo, Plantilla) and ultimo.nombre == "seguimiento_lead"
    reloj.avanzar(hours=48)  # 72 h: segundo y último
    assert s.embudo.tareas(s.reloj())["seguimientos"] == 1
    reloj.avanzar(hours=12)
    assert s.embudo.tareas(s.reloj())["sin_respuesta"] == 0
    reloj.avanzar(hours=12)  # 24 h después del último: se da por perdido
    assert s.embudo.tareas(s.reloj())["sin_respuesta"] == 1
    assert s.almacen.lead(1)["estado"] == "sin_respuesta"
    reloj.avanzar(days=10)
    s.embudo.tareas(s.reloj())
    assert len(wa.para(ANA)) == 3  # primer contacto + 2 seguimientos, nunca más


def test_no_se_escribe_de_noche(s, wa, reloj):
    s.embudo.recibir(lead_form(), s.reloj())
    reloj.avanzar(hours=24 + 11)  # 22:00 en Buenos Aires
    assert s.embudo.tareas(s.reloj())["seguimientos"] == 0
    reloj.avanzar(hours=11)  # 09:00
    assert s.embudo.tareas(s.reloj())["seguimientos"] == 1


def test_con_ventana_abierta_el_seguimiento_es_texto(config, wa, crm, reloj):
    from leads.servicios import armar
    from conftest import Charla
    config.seguimientos_horas = (2, 24)
    s = armar(config, whatsapp=wa, crm=crm, reloj=reloj)
    s.embudo.recibir(lead_form(), s.reloj())
    Charla(s)("necesito un service")
    reloj.avanzar(hours=2)
    assert s.embudo.tareas(s.reloj())["seguimientos"] == 1
    ultimo = wa.para(ANA)[-1]
    assert isinstance(ultimo, Texto) and "barrio" in ultimo.texto


def test_seguimiento_no_se_duplica_entre_procesos(s, wa, reloj):
    s.embudo.recibir(lead_form(), s.reloj())
    reloj.avanzar(hours=24)
    lead = s.almacen.lead(1)
    resultados = []
    hilos = [threading.Thread(target=lambda: resultados.append(s.embudo.seguimiento(lead, s.reloj()))) for _ in range(6)]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join()
    assert resultados.count("seguimientos") == 1 and len(wa.para(ANA)) == 2


def test_lead_pausado_no_recibe_seguimientos(s, wa, reloj):
    s.embudo.recibir(lead_form(), s.reloj())
    s.almacen.actualizar(1, s.reloj(), bot_pausado=1)
    reloj.avanzar(hours=30)
    assert s.embudo.tareas(s.reloj())["seguimientos"] == 0


def test_crm_sincroniza_y_reintenta(s, crm, reloj):
    s.embudo.recibir(lead_form(), s.reloj())
    crm.fallar = ErrorCRM("CRM caído")
    assert s.embudo.tareas(s.reloj())["crm_error"] == 1
    assert s.almacen.lead(1)["crm_estado"] == "pendiente"
    crm.fallar = None
    assert s.embudo.tareas(s.reloj())["crm_ok"] == 0  # todavía no le toca (espera creciente)
    reloj.avanzar(minutes=3)
    assert s.embudo.tareas(s.reloj())["crm_ok"] == 1
    lead = s.almacen.lead(1)
    assert lead["crm_estado"] == "ok" and lead["crm_id"] == "falso-1"
    assert crm.contactos["falso-1"]["telefono"] == ANA


def test_crm_error_definitivo_no_reintenta(s, crm):
    s.embudo.recibir(lead_form(), s.reloj())
    crm.fallar = ErrorCRM("token inválido", reintentable=False, status=401)
    s.embudo.tareas(s.reloj())
    assert s.almacen.lead(1)["crm_estado"] == "error" and s.almacen.crm_pendientes(s.reloj()) == []


def test_crm_recibe_la_calificacion_final(s, crm, reloj):
    from conftest import Charla
    s.embudo.recibir(lead_form(), s.reloj())
    s.embudo.tareas(s.reloj())
    ana = Charla(s)
    for t in ("instalación", "CABA", "urgente", "400 mil"):
        ana(t)
    s.embudo.tareas(s.reloj())
    contacto = crm.contactos[s.almacen.lead(1)["crm_id"]]
    assert contacto["temperatura"] == "caliente" and contacto["estado"] == "calificado" and crm.llamadas == 2


def test_cambio_durante_el_envio_al_crm_no_se_pierde(s, crm):
    s.embudo.recibir(lead_form(), s.reloj())
    original = crm.guardar

    def guardar_y_cambiar(lead):
        s.almacen.encolar_crm(1, s.reloj().replace(second=30))  # otro cambio llegó mientras se enviaba
        return original(lead)

    crm.guardar = guardar_y_cambiar
    s.embudo.tareas(s.reloj())
    assert len(s.almacen.crm_pendientes(s.reloj().replace(minute=1))) == 1
