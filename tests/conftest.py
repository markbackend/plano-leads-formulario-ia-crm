"""Fixtures: base temporal, reloj que se puede mover, WhatsApp/CRM/IA falsos. Sin internet."""

import hashlib
import hmac
import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from leads.app import crear_app
from leads.config import RAIZ, Config
from leads.crm import CRMFalso
from leads.fuentes import LeadEntrante, LectorFalso
from leads.servicios import armar
from leads.whatsapp import ClienteFalso, Entrante

SECRETO_META = "secreto-meta-de-prueba"
SECRETO_FORM = "secreto-form-de-prueba"
SECRETO_TYPEFORM = "secreto-typeform-de-prueba"
CLAVE = "clave-del-tablero-123"
VERIFICAR = "verificar-de-prueba"
VENDEDOR = "5491199999999"
ANA = "5491158973378"


class Reloj:
    """Lunes 30-11-2026 11:00 en Buenos Aires (14:00 UTC): dentro del horario de envío."""

    def __init__(self):
        self.ahora = datetime(2026, 11, 30, 14, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.ahora

    def avanzar(self, **kw) -> None:
        self.ahora += timedelta(**kw)


@pytest.fixture
def reloj():
    return Reloj()


@pytest.fixture
def config(tmp_path):
    return Config(base_datos=tmp_path / "leads.db", negocio=RAIZ / "negocio.json", meta_app_secret=SECRETO_META,
                  meta_verify_token=VERIFICAR, formulario_secreto=SECRETO_FORM, typeform_secreto=SECRETO_TYPEFORM,
                  admin_clave=CLAVE, vendedor_telefono=VENDEDOR, crm="ninguno")


@pytest.fixture
def wa():
    return ClienteFalso()


@pytest.fixture
def crm():
    return CRMFalso()


@pytest.fixture
def lector():
    return LectorFalso()


@pytest.fixture
def s(config, wa, crm, lector, reloj):
    return armar(config, whatsapp=wa, crm=crm, lector_meta=lector, reloj=reloj)


@pytest.fixture
def http(s):
    with TestClient(crear_app(s, iniciar_tareas=False)) as c:
        yield c


def lead_form(telefono=ANA, email=None, nombre="Ana Pérez", id_externo="f1", **campos) -> LeadEntrante:
    return LeadEntrante(fuente="formulario", id_externo=id_externo, telefono=telefono, email=email, nombre=nombre,
                        campos=campos)


class Charla:
    """Conversar con el bot como si fuera el lead."""

    def __init__(self, s, telefono=ANA):
        self.s, self.telefono, self.n = s, telefono, 0

    def __call__(self, texto: str, nombre="Ana") -> list[str]:
        self.n += 1
        return self.s.embudo.mensaje(Entrante(f"wamid.{self.telefono}.{self.n}", self.telefono, texto, nombre=nombre),
                                     self.s.reloj())


@pytest.fixture
def ana(s):
    return Charla(s)


def firmar_meta(cuerpo: bytes, secreto: str = SECRETO_META) -> str:
    return "sha256=" + hmac.new(secreto.encode(), cuerpo, hashlib.sha256).hexdigest()


def aviso_whatsapp(mensajes: list[dict]) -> bytes:
    return json.dumps({"object": "whatsapp_business_account", "entry": [{"id": "WABA", "changes": [{"field": "messages",
            "value": {"messaging_product": "whatsapp", "metadata": {"phone_number_id": "123"},
                      "contacts": [{"wa_id": m["from"], "profile": {"name": "Ana"}} for m in mensajes],
                      "messages": mensajes}}]}]}).encode()


def aviso_leadgen(leadgen_id="444555666", form_id="111", ad_id="222") -> bytes:
    return json.dumps({"object": "page", "entry": [{"id": "PAGE", "time": 1764511200, "changes": [{"field": "leadgen",
            "value": {"leadgen_id": leadgen_id, "page_id": "PAGE", "form_id": form_id, "ad_id": ad_id,
                      "adgroup_id": ad_id, "created_time": 1764511200}}]}]}).encode()


def typeform(event_id="ev1", answers=None, hidden=None) -> dict:
    return {"event_id": event_id, "event_type": "form_response", "form_response": {
        "form_id": "AbC123", "token": "tok" + event_id, "submitted_at": "2026-11-30T14:00:00Z", "hidden": hidden or {},
        "answers": answers if answers is not None else [
            {"type": "text", "text": "Juan Gómez", "field": {"id": "a", "type": "short_text", "ref": "nombre"}},
            {"type": "phone_number", "phone_number": "+5491122334455", "field": {"id": "b", "type": "phone_number", "ref": "cel"}},
            {"type": "email", "email": "Juan@Mail.com", "field": {"id": "c", "type": "email", "ref": "mail_contacto"}},
            {"type": "choice", "choice": {"label": "Reparación"}, "field": {"id": "d", "type": "multiple_choice", "ref": "servicio"}},
        ]}}
