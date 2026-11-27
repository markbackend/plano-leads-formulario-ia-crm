"""Normalización (teléfonos 549, emails), extracción por reglas y puntaje."""

import json

import pytest

from leads import extraccion
from leads.config import RAIZ, Config
from leads.negocio import ErrorNegocio, calificar, cargar
from leads.normalizar import DatoInvalido, email, nombre, sin_acentos, telefono_ar

NEG = cargar(RAIZ / "negocio.json")


@pytest.mark.parametrize("entrada", ["011 15 5897-3378", "11 5897 3378", "+54 9 11 5897-3378", "+54 11 5897 3378",
                                     "5491158973378", "54 11 15 5897 3378", "(011) 5897-3378", "0054 9 11 5897 3378",
                                     "1158973378"])
def test_telefono_buenos_aires_en_todos_los_formatos(entrada):
    assert telefono_ar(entrada) == "5491158973378"


@pytest.mark.parametrize("entrada,esperado", [("0351 15 123-4567", "5493511234567"), ("2965 15 412345", "5492965412345"),
                                               ("+1 (305) 555-0100", "13055550100"), ("+34 612 345 678", "34612345678")])
def test_telefono_interior_y_exterior(entrada, esperado):
    assert telefono_ar(entrada) == esperado


@pytest.mark.parametrize("entrada", ["123", "abc", "11 5897", "+1 2"])
def test_telefono_invalido(entrada):
    with pytest.raises(DatoInvalido):
        telefono_ar(entrada)


def test_telefono_vacio_es_none():
    assert telefono_ar("") is None and telefono_ar(None) is None and telefono_ar("   ") is None


def test_email():
    assert email("  Ana.Perez+obra@Gmail.COM ") == "ana.perez+obra@gmail.com"
    assert email("") is None
    for malo in ("ana", "ana@", "@x.com", "ana@@x.com", "ana perez@x.com"):
        with pytest.raises(DatoInvalido):
            email(malo)


def test_nombre_saca_controles_y_espacios():
    assert nombre("  José\x00   María\n Núñez ") == "José María Núñez"
    assert sin_acentos("Vicente LÓPEZ") == "vicente lopez"


@pytest.mark.parametrize("texto,valor,moneda", [
    ("$ 150.000", 150000, "ARS"), ("150 mil", 150000, "ARS"), ("unos 300 lucas", 300000, "ARS"),
    ("1,5 palos", 1500000, "ARS"), ("entre 100 y 200 mil", 200000, "ARS"), ("1.200.000 pesos", 1200000, "ARS"),
    ("500 dólares", 500, "USD"), ("USD 800", 800, "USD"), ("200", None, None), ("no sé", None, None)])
def test_montos(texto, valor, moneda):
    assert extraccion.monto(texto) == (valor, moneda)


@pytest.mark.parametrize("texto,nivel", [("Urgente!", "alta"), ("esta semana si se puede", "alta"), ("ya", "alta"),
                                         ("no es urgente", "baja"), ("sin apuro", "baja"), ("estoy cotizando", "baja"),
                                         ("el mes que viene", "media"), ("en las próximas semanas", "media"),
                                         ("ya tengo el equipo", None), ("hola", None)])
def test_urgencia(texto, nivel):
    assert extraccion.urgencia(texto) == nivel


def test_extraer_segun_la_pregunta():
    assert extraccion.extraer("Olivos", NEG, "zona") == {"zona": "Vicente López"}
    assert extraccion.extraer("Pilar", NEG, "zona") == {"zona": "Pilar"}  # fuera de zona: se guarda igual
    assert extraccion.extraer("no sé", NEG, "presupuesto") == {"presupuesto_texto": "no sabe"}
    assert extraccion.extraer("tengo 2 equipos", NEG, None) == {}  # un número suelto no es presupuesto
    todo = extraccion.extraer("Necesito instalar un split en Martínez esta semana, tengo 400 mil", NEG)
    assert todo["zona"] == "San Isidro" and todo["urgencia"] == "alta" and todo["presupuesto_monto"] == 400000
    assert "necesidad" in todo and extraccion.faltantes(todo) == []


def test_calificar_caliente():
    c = calificar(NEG, {"necesidad": "instalar split", "zona": "Olivos", "urgencia": "alta", "presupuesto_monto": 700000})
    assert (c.puntaje, c.temperatura) == (10, "caliente")
    assert "instalación" in c.motivo and "presupuesto alto" in c.motivo


def test_calificar_tibio_y_frio():
    tibio = calificar(NEG, {"necesidad": "service", "zona": "CABA", "urgencia": "baja", "presupuesto_texto": "no sabe"})
    assert tibio.temperatura == "tibio" and tibio.puntaje == 6
    frio = calificar(NEG, {"necesidad": "pintar la casa", "urgencia": "baja", "presupuesto_monto": 10000})
    assert frio.temperatura == "frio" and "presupuesto bajo" in frio.motivo and "sin dato de zona" in frio.motivo


def test_fuera_de_zona_nunca_es_caliente():
    c = calificar(NEG, {"necesidad": "instalación", "zona": "Mar del Plata", "urgencia": "alta", "presupuesto_monto": 900000})
    assert c.puntaje == 8 and c.temperatura == "frio" and "fuera de zona" in c.motivo


def test_presupuesto_en_otra_moneda_se_marca_para_revisar():
    c = calificar(NEG, {"presupuesto_monto": 500, "presupuesto_moneda": "USD"})
    assert "revisarlo a mano" in c.motivo and c.puntaje == 1


def test_negocio_invalido(tmp_path):
    p = tmp_path / "n.json"
    for contenido in ("{", json.dumps({"nombre": ""}), json.dumps({"nombre": "X", "servicios": [], "zonas": ["a"]}),
                      json.dumps({"nombre": "X", "servicios": ["a"], "zonas": ["b"], "umbral_tibio": 8, "umbral_caliente": 5})):
        p.write_text(contenido, encoding="utf-8")
        with pytest.raises(ErrorNegocio):
            cargar(p)
    with pytest.raises(ErrorNegocio):
        cargar(tmp_path / "no-existe.json")


def test_config_valida_valores(monkeypatch):
    monkeypatch.setenv("CRM", "salesforce")
    with pytest.raises(ValueError, match="CRM"):
        Config.desde_entorno(archivo_env=None)
    monkeypatch.setenv("CRM", "hubspot")
    monkeypatch.setenv("SEGUIMIENTOS_HORAS", "72,24")
    with pytest.raises(ValueError, match="SEGUIMIENTOS_HORAS"):
        Config.desde_entorno(archivo_env=None)
    monkeypatch.setenv("SEGUIMIENTOS_HORAS", "24, 72")
    monkeypatch.setenv("MAX_PREGUNTAS", "muchas")
    with pytest.raises(ValueError, match="MAX_PREGUNTAS"):
        Config.desde_entorno(archivo_env=None)
    monkeypatch.setenv("MAX_PREGUNTAS", "6")
    c = Config.desde_entorno(archivo_env=None)
    assert c.seguimientos_horas == (24, 72) and c.max_preguntas == 6 and c.crm == "hubspot"
