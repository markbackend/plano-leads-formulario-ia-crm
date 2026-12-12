"""Configuración del cliente con un dato absurdo: frena el arranque y el mensaje dice el VALOR EXACTO a poner.

Lección del motor local que adapta los planos: corrige el error si el mensaje dice "Arreglo: poné X", y no si solo
explica la regla. Cada prueba falla con el código anterior (mensajes sin el valor o dato que pasaba sin aviso)."""

import json

import pytest

from leads.config import RAIZ, Config
from leads.negocio import ErrorNegocio, cargar

BASE = json.loads((RAIZ / "negocio.json").read_text(encoding="utf-8"))


def negocio(tmp_path, **cambios):
    datos = {**BASE, **cambios}
    for k, v in cambios.items():
        if v is None:
            del datos[k]
    ruta = tmp_path / "negocio.json"
    ruta.write_text(json.dumps(datos, ensure_ascii=False), encoding="utf-8")
    return ruta


@pytest.mark.parametrize("cambios, arreglo", [
    ({"presupuesto_minimo": "150.000"}, 'Arreglo: poné "presupuesto_minimo": 150000'),
    ({"presupuesto_alto": "$ 600.000"}, 'Arreglo: poné "presupuesto_alto": 600000'),
    ({"presupuesto_minimo": 300000, "presupuesto_alto": 100000}, 'Arreglo: poné "presupuesto_alto": 1200000'),
    ({"presupuesto_minimo": -5}, 'Arreglo: poné "presupuesto_minimo": 0'),
    ({"umbral_caliente": 70, "umbral_tibio": 40}, 'Arreglo: poné "umbral_tibio": 4 y "umbral_caliente": 7'),
    ({"umbral_caliente": 4, "umbral_tibio": 7}, 'Arreglo: poné "umbral_tibio": 4 y "umbral_caliente": 7'),
    ({"moneda": "pesos"}, 'Arreglo: poné "moneda": "ARS"'),
    ({"moneda": "US$"}, 'Arreglo: poné "moneda": "USD"'),
    ({"mensaje_cierre": None}, 'Arreglo: poné "mensaje_cierre": "Gracias.'),
    ({"mensaje_baja": "  "}, 'Arreglo: poné "mensaje_baja": "Listo, no te vamos a escribir más.'),
    ({"nombre": ""}, 'Arreglo: poné "nombre"'),
])
def test_negocio_absurdo_dice_el_valor_exacto(tmp_path, cambios, arreglo):
    with pytest.raises(ErrorNegocio) as e:
        cargar(negocio(tmp_path, **cambios))
    assert arreglo in str(e.value)


def test_sinonimo_en_dos_zonas_dice_cual_sacar(tmp_path):
    """'Olivos' en Vicente López y en San Isidro: siempre gana la primera y San Isidro nunca se elige por Olivos."""
    zonas = ["Vicente López|Olivos", "San Isidro|Olivos|Martínez"]
    with pytest.raises(ErrorNegocio) as e:
        cargar(negocio(tmp_path, zonas=zonas))
    assert "Arreglo: sacá 'olivos' de la línea de 'San Isidro'" in str(e.value)


def test_negocio_de_ejemplo_sigue_cargando():
    n = cargar(RAIZ / "negocio.json")
    assert n.moneda == "ARS" and n.presupuesto_alto == 600000


def test_monto_numerico_con_decimales_se_acepta(tmp_path):
    assert cargar(negocio(tmp_path, presupuesto_minimo=150000.0)).presupuesto_minimo == 150000


# ------------------------------------------------------------------------------------------ .env
def cfg(**kw):
    return Config(negocio=RAIZ / "negocio.json", **kw)


@pytest.mark.parametrize("kw, arreglo", [
    ({"vendedor_telefono": "11 5897-3378"}, "Arreglo: poné VENDEDOR_TELEFONO=5491158973378"),
    ({"vendedor_telefono": "+54 9 11 5897-3378"}, "Arreglo: poné VENDEDOR_TELEFONO=5491158973378"),
    ({"vendedor_telefono": "541158973378"}, "Arreglo: poné VENDEDOR_TELEFONO=5491158973378"),
    ({"vendedor_telefono": "15 5897-3378"}, "ej. VENDEDOR_TELEFONO=5491158973378"),
    ({"crm": "hubspott"}, "Arreglo: poné CRM=hubspot"),
    ({"crm": "excel"}, "Arreglo: poné CRM=ninguno"),
    ({"proveedor_ia": "anthropics"}, "Arreglo: poné PROVEEDOR_IA=anthropic"),
    ({"hora_envio_desde": 21, "hora_envio_hasta": 9}, "Arreglo: poné HORA_ENVIO_DESDE=9 y HORA_ENVIO_HASTA=20"),
    ({"graph_version": "27"}, "Arreglo: poné GRAPH_VERSION=v27.0"),
    ({"graph_version": "v27"}, "Arreglo: poné GRAPH_VERSION=v27.0"),
    ({"whatsapp_phone_number_id": "5491158973378"}, "es un número de teléfono, no el id"),
    ({"whatsapp_phone_number_id": "+54 9 11 5897-3378"}, "Identificador del número de teléfono"),
    ({"sheets_id": "https://docs.google.com/spreadsheets/d/1AbC-x_9/edit#gid=0"}, "Arreglo: poné SHEETS_ID=1AbC-x_9"),
    ({"campos_extra": "barrio_obra=localidad"}, "Arreglo: poné barrio_obra=zona dentro de CAMPOS_EXTRA"),
    ({"campos_extra": "tu_cel=telefonos"}, "Arreglo: poné tu_cel=telefono dentro de CAMPOS_EXTRA"),
])
def test_env_absurdo_dice_el_valor_exacto(kw, arreglo):
    with pytest.raises(ValueError) as e:
        cfg(**kw).validar()
    assert arreglo in str(e.value)


def test_env_valido_no_se_frena():
    cfg(vendedor_telefono="5491158973378", whatsapp_phone_number_id="106540352242922", graph_version="v27.0",
        sheets_id="1AbC-x_9", campos_extra="barrio_obra=zona,tu_cel=telefono").validar()
