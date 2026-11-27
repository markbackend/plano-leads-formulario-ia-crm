"""Demo de punta a punta, sin internet ni cuentas (WhatsApp, IA y CRM falsos, base temporal).

    .venv/Scripts/python.exe demo.py

Recorre: lead por formulario firmado -> plantilla de primer contacto -> charla de calificación por WhatsApp ->
puntaje y aviso al vendedor -> CRM. Después un lead de Typeform, uno de Meta Lead Ads, un duplicado, uno que no
responde (seguimientos con tope) y el tablero.
"""

import base64
import hashlib
import hmac
import json
import logging
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from leads import firmas
from leads.app import crear_app
from leads.config import RAIZ, Config
from leads.crm import CRMFalso
from leads.fuentes import LectorFalso
from leads.servicios import armar
from leads.whatsapp import ClienteFalso, Entrante, resumen

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")


class Reloj:
    def __init__(self):
        self.ahora = datetime(2026, 11, 30, 13, 0, tzinfo=timezone.utc)  # lunes 10:00 en Buenos Aires

    def __call__(self):
        return self.ahora


def titulo(texto):
    print(f"\n=== {texto} ===")


def main() -> None:
    logging.basicConfig(level=logging.WARNING, format="  (log) %(levelname)s %(name)s: %(message)s")
    carpeta = Path(tempfile.mkdtemp(prefix="demo-leads-"))
    # Valores de mentira, solo para esta demo (los reales van en el .env).
    demo = {"form": "demo-form", "typeform": "demo-typeform", "meta": "demo-meta", "admin": "clave-demo-123456"}
    config = Config(base_datos=carpeta / "demo.db", negocio=RAIZ / "negocio.json", formulario_secreto=demo["form"],
                    typeform_secreto=demo["typeform"], meta_app_secret=demo["meta"], admin_clave=demo["admin"],
                    vendedor_telefono="5491199999999", crm="ninguno")
    reloj, wa, crm = Reloj(), ClienteFalso(), CRMFalso()
    lector = LectorFalso({"900100200": {"id": "900100200", "field_data": [
        {"name": "full_name", "values": ["Carla Ruiz"]}, {"name": "phone_number", "values": ["+54 9 11 6666-7777"]},
        {"name": "email", "values": ["carla@ejemplo.com"]}, {"name": "zona", "values": ["Nordelta"]}]}})
    s = armar(config, whatsapp=wa, crm=crm, lector_meta=lector, reloj=reloj)
    http = TestClient(crear_app(s, iniciar_tareas=False))
    vistos = {"n": 0}

    def nuevos_envios():
        for _, salida in wa.enviados[vistos["n"]:]:
            quien = "VENDEDOR" if salida.para == config.vendedor_telefono else f"+{salida.para}"
            print(f"  Bot -> {quien}: {resumen(salida)}")
        vistos["n"] = len(wa.enviados)

    titulo("1. Llega un lead desde el formulario del sitio (webhook JSON firmado)")
    cuerpo = json.dumps({"id": "wp-1001", "nombre": "Ana Pérez", "telefono": "011 15 5897-3378",
                         "mensaje": "Quiero presupuesto", "consentimiento": True, "origen": "landing-verano"}).encode()
    firma = firmas.firmar_formulario(cuerpo, "demo-form", int(reloj().timestamp()))
    r = http.post("/webhooks/formulario", content=cuerpo, headers={"X-Firma": firma})
    print(f"  POST /webhooks/formulario -> {r.status_code} {r.json()}")
    nuevos_envios()

    titulo("2. Ana contesta por WhatsApp y el bot la califica")
    for i, texto in enumerate(("Hola! Necesito instalar dos splits", "Es en Martínez", "Lo antes posible, se viene el calor",
                               "Tengo unos 700 mil")):
        print(f"  Ana: {texto}")
        # En producción esto llega por POST /webhooks/meta (ver tests/test_app.py); acá se llama directo.
        s.embudo.mensaje(Entrante(f"wamid.ana.{i}", "5491158973378", texto, nombre="Ana"), reloj())
        nuevos_envios()
    lead = s.almacen.lead(1)
    print(f"  => {lead['temperatura'].upper()} {lead['puntaje']}/10. Motivo: {lead['motivo']}")

    titulo("3. Llega un lead de Typeform (firma base64) y uno de Meta Lead Ads")
    tf = {"event_id": "01TF", "event_type": "form_response", "form_response": {"form_id": "abc", "token": "t1", "hidden": {},
          "answers": [{"type": "text", "text": "Diego Sosa", "field": {"ref": "nombre"}},
                      {"type": "phone_number", "phone_number": "+5491144445555", "field": {"ref": "cel"}},
                      {"type": "choice", "choice": {"label": "Mantenimiento"}, "field": {"ref": "servicio"}},
                      {"type": "text", "text": "Pilar", "field": {"ref": "zona"}},
                      {"type": "text", "text": "sin apuro", "field": {"ref": "urgencia"}},
                      {"type": "text", "text": "no sé", "field": {"ref": "presupuesto"}}]}}
    cuerpo = json.dumps(tf).encode()
    firma = "sha256=" + base64.b64encode(hmac.new(b"demo-typeform", cuerpo, hashlib.sha256).digest()).decode()
    print(f"  POST /webhooks/typeform -> {http.post('/webhooks/typeform', content=cuerpo, headers={'Typeform-Signature': firma}).status_code}")
    diego = s.almacen.lead_por_telefono("5491144445555")
    print(f"  Diego completó todo en el formulario => {diego['temperatura']} {diego['puntaje']}/10 ({diego['motivo']})")
    aviso = json.dumps({"object": "page", "entry": [{"id": "PAGE", "changes": [{"field": "leadgen", "value": {
        "leadgen_id": "900100200", "form_id": "77", "ad_id": "88", "page_id": "PAGE", "created_time": 1764511200}}]}]}).encode()
    firma = "sha256=" + hmac.new(b"demo-meta", aviso, hashlib.sha256).hexdigest()
    print(f"  POST /webhooks/meta (leadgen) -> {http.post('/webhooks/meta', content=aviso, headers={'X-Hub-Signature-256': firma}).json()}")
    nuevos_envios()

    titulo("4. Ana vuelve a llenar el formulario con otro formato de teléfono: no se duplica")
    cuerpo = json.dumps({"id": "wp-1002", "nombre": "Ana", "telefono": "+54 9 11 5897 3378", "email": "ana@ejemplo.com"}).encode()
    firma = firmas.firmar_formulario(cuerpo, "demo-form", int(reloj().timestamp()))
    http.post("/webhooks/formulario", content=cuerpo, headers={"X-Firma": firma})
    ana = s.almacen.lead(1)
    print(f"  Leads en total: {s.almacen.contar_por()['total']} · Ana llegó {ana['veces_recibido']} veces · email agregado: {ana['email']}")
    if len(wa.enviados) > vistos["n"]:
        nuevos_envios()
    else:
        print("  (no se le volvió a escribir)")

    titulo("5. Carla (Meta) no responde: seguimientos con tope")
    for horas in (24, 72, 96):
        reloj.ahora = datetime(2026, 11, 30, 13, 0, tzinfo=timezone.utc) + timedelta(hours=horas)
        cuenta = s.embudo.tareas(reloj())
        print(f"  +{horas} h: {cuenta}")
        nuevos_envios()
    print(f"  Estado de Carla: {s.almacen.lead_por_telefono('5491166667777')['estado']}")

    titulo("6. CRM (falso) y tablero")
    for crm_id, contacto in crm.contactos.items():
        print(f"  CRM {crm_id}: {contacto['nombre']} · {contacto['estado']} · {contacto['temperatura'] or '-'}")
    r = http.get("/admin/api/resumen", headers={"Authorization": "Bearer clave-demo-123456"})
    print(f"  GET /admin/api/resumen -> {r.json()}")
    print(f"\n  Tablero en el servidor real: http://127.0.0.1:8000/admin/leads (base de esta demo: {carpeta})")

    # Verificaciones: si algo del flujo se rompe, la demo lo dice.
    ana, diego = s.almacen.lead(1), s.almacen.lead_por_telefono("5491144445555")
    carla = s.almacen.lead_por_telefono("5491166667777")
    assert (ana["temperatura"], ana["puntaje"], ana["veces_recibido"]) == ("caliente", 10, 2)
    assert diego["temperatura"] == "frio" and carla["estado"] == "sin_respuesta" and carla["seguimientos"] == 2
    assert len(wa.para(config.vendedor_telefono)) == 1 and len(crm.contactos) == 3
    print("\nDEMO OK")


if __name__ == "__main__":
    main()
